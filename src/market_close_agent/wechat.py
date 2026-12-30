"""WeChat Official Account draft-only client. No publishing or mass messaging."""

import base64
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from .ingest.database import ExchangeDatabase

DELIVERY_FIELDS = [
    ("id", "INTEGER PRIMARY KEY", "本地稿件编号"),
    ("status", "TEXT NOT NULL", "微信草稿提交或回查状态"),
    ("media_id", "TEXT NOT NULL DEFAULT ''", "微信草稿素材编号"),
    ("error", "TEXT NOT NULL DEFAULT ''", "最近一次异常摘要"),
    ("revision", "INTEGER NOT NULL", "提交时的本地版本"),
    ("updated_at", "TEXT NOT NULL", "最近一次草稿操作时间"),
]


class Rejected(ValueError):
    """The API explicitly declined a request."""


def _request(endpoint, token="", *, data=None, image=None, params=None):
    query = dict(params or {})
    if token:
        query["access_token"] = token
    kwargs = ({"files": {"media": ("photo.jpg", image, "image/jpeg")}} if image else
              {"data": json.dumps(data, ensure_ascii=False).encode("utf-8"),
               "headers": {"Content-Type": "application/json; charset=utf-8"}})
    try:
        response = requests.post("https://api.weixin.qq.com/cgi-bin/" + endpoint,
                                 params=query, timeout=(6, 35), allow_redirects=False, **kwargs)
        response.raise_for_status()
        result = response.json()
    except (requests.RequestException, ValueError):
        # A requests exception can contain an access token in its URL.
        raise ValueError(f"微信 {endpoint} 请求未得到有效响应") from None
    code = result.get("errcode", 0)
    if code:
        tips = {40164: "请在公众号后台核对服务器 IP 白名单", 40001: "请检查 AppSecret 或访问凭据",
                40125: "请检查 AppSecret", 40013: "请核对 AppID", 48001: "账号没有该接口权限",
                45009: "接口调用次数已达上限", 40007: "素材编号无效，请检查草稿箱"}
        raise Rejected(f"微信 {endpoint} 错误 {code}，{tips.get(code, '请在微信开发者平台核查错误码')}")
    return result


def _account(state: Path):
    path = state / "wechat-account.json"
    return json.loads(path.read_text()) if path.exists() else {}


def _file(appid):
    if not re.fullmatch(r"wx[0-9A-Za-z]{16}", appid):
        raise ValueError("请先配置微信 AppID")
    return Path.home() / ".config" / "market-close-agent" / (appid + ".secret")


def info(state: Path):
    account = _account(state)
    appid = account.get("appid", "")
    server = account.get("server", "")
    return {key: account.get(key, "") for key in ("appid", "account", "original_id")} | {
        "server": server,
        "dot": bool(server and account.get("dot")),
        "configured": bool(appid and (server or _file(appid).is_file()))
    }


def _remote(account, action, **payload):
    server = account["server"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", server):
        raise Rejected("微信服务器地址格式不正确")
    command = ["ssh", "-T", "-F", "/dev/null", "-o", "StrictHostKeyChecking=yes",
               "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=10"]
    env = os.environ.copy()
    if account.get("ssh_login"):
        login = Path(account["ssh_login"]).expanduser()
        helper = Path(__file__).resolve().parents[2] / "deploy" / "wechat_askpass.py"
        if not login.is_file() or not os.access(helper, os.X_OK):
            raise Rejected("无法访问 SSH 登录文件或工作台登录助手")
        env.update(WORKBENCH_SSH_LOGIN=str(login), SSH_ASKPASS_REQUIRE="force",
                   SSH_ASKPASS=str(helper))
        command.extend(["-o", "NumberOfPasswordPrompts=1", "-o", "PreferredAuthentications=password"])
    else:
        command.extend(["-o", "BatchMode=yes"])
    script = "dot_editor.py --export" if action == "sync" else "wechat_draft.py"
    command.extend(["root@" + server, "cd /root/zhanghaobo_workbench && exec python3 -I " + script])
    data = json.dumps(dict(payload, appid=account["appid"], action=action),
                      ensure_ascii=False).encode()
    try:
        proc = subprocess.run(command, input=data, capture_output=True, timeout=245, env=env)
    except OSError:
        raise Rejected("无法启动 SSH 客户端") from None
    except subprocess.TimeoutExpired:
        raise ValueError("微信服务器响应超时") from None
    if proc.returncode and not proc.stdout and any(msg in proc.stderr for msg in (
            b"Permission denied (", b"Host key verification failed", b"Could not resolve hostname",
            b"connect to host ")):
        raise Rejected("无法连接微信服务器，请检查 SSH 授权和网络")
    try:
        result = json.loads(proc.stdout.splitlines()[-1])
        if not isinstance(result, dict) or proc.returncode:
            raise ValueError
    except (IndexError, ValueError):
        raise ValueError("未收到微信服务器的完整回执") from None
    if not result.get("ok") and not result.get("uncertain"):
        raise Rejected(result.get("error") or "服务器未能验证微信草稿权限")
    return result


def sync_dot(db, state):
    from .tech_article import import_verified

    account = _account(state)
    if not account.get("dot") or not account.get("server"):
        raise ValueError("尚未启用 Dot 同步")
    with db.connect() as conn:
        known = [row[0] for row in conn.execute("SELECT slot FROM workbench_tech")]
    batch = _remote(account, "sync", known=known)
    added = sum(import_verified(db, row) for row in batch["articles"])
    return {"ok": True, "added": added, "more": batch["more"]}


def _token(state, secret=None):
    appid = _account(state).get("appid", "")
    path = _file(appid)
    if secret is None:
        if not path.is_file():
            raise ValueError("未连接微信，请在工作台配置 AppSecret")
        secret = path.read_text().strip()
    return _request("stable_token", data={"grant_type": "client_credential", "appid": appid,
                                          "secret": secret, "force_refresh": False})["access_token"]


def connect(state, secret):
    account = _account(state)
    if account.get("server"):
        result = _remote(account, "check")
        return {"ok": True, "mode": result["mode"]}
    secret = secret.strip()
    if not secret or len(secret) > 256:
        raise ValueError("请输入 AppSecret")
    _token(state, secret)
    path = _file(_account(state)["appid"])
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        f.write(secret)
    os.replace(f.name, path)
    return {"ok": True}


def _plain(markup):
    return "".join(BeautifulSoup(markup, "html.parser").get_text().split())


def verify(token, media_id, title, content, thumb):
    news = _request("draft/get", token, data={"media_id": media_id}).get("news_item") or []
    if len(news) != 1:
        raise ValueError("回查草稿数量不符")
    _verify_saved(news[0], title, content, thumb)


def _verify_saved(saved, title, content, thumb):
    body = saved.get("content", "")
    if saved.get("title") != title or saved.get("thumb_media_id") != thumb:
        raise ValueError("回查标题或封面不符")
    actual = BeautifulSoup(body, "html.parser").find_all("img")
    expected = BeautifulSoup(content, "html.parser").find_all("img")
    if len(actual) != len(expected) or any(
            not (i.get("src") or i.get("data-src") or "").startswith(("https://", "http://"))
            for i in actual):
        raise ValueError("回查正文图片不完整")
    if _plain(content) != _plain(body):
        raise ValueError("回查正文文字不一致")


def deliver(db: ExchangeDatabase, state: Path, item_id: int, now: str, revision: int):
    from .tech_article import render_body, images, jpeg

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        item = conn.execute("SELECT * FROM workbench_item WHERE id=?", (item_id,)).fetchone()
        if not item or item["revision"] != revision or item["status"] == "已发布":
            raise ValueError("请刷新后选择未发布的最新版本")
        last = conn.execute("SELECT * FROM workbench_delivery WHERE id=?", (item_id,)).fetchone()
        if item["draft_saved"] or (last and last["status"] != "失败"):
            raise ValueError("该稿件已入箱、正在提交或结果待核对，请先检查微信草稿箱")
        cover = conn.execute("SELECT image FROM workbench_cover WHERE id=?", (item_id,)).fetchone()
        if not cover or not item["body"].strip() or len(item["title"]) > 32:
            raise ValueError("需要上传封面、填写正文，标题最多 32 个字")
        figures = images(conn, item_id)
        conn.execute("INSERT OR REPLACE INTO workbench_delivery VALUES (?, '提交中', '', '', ?, ?)",
                     (item_id, revision, now))
    media_id, uncertain = "", False
    try:
        content = render_body(item["body"], [f"figure-{i}" for i in range(len(figures))])
        if len(content) + 500 * len(figures) >= 20000:
            raise ValueError("正文排版后过长，请精简")
        account = _account(state)
        photo = jpeg(cover["image"])
        if account.get("server"):
            uncertain = True
            result = _remote(account, "draft", title=item["title"], content=content,
                             cover=base64.b64encode(photo).decode(),
                             figures=[base64.b64encode(f).decode() for f in figures])
            media_id = result.get("media_id", "")
            if not result.get("ok") or not media_id:
                raise ValueError(result.get("error") or "微信未返回草稿编号")
            _verify_saved(result["saved"], item["title"], content, result["thumb"])
        else:
            token = _token(state)
            urls = [_request("media/uploadimg", token, image=figure)["url"] for figure in figures]
            content = render_body(item["body"], urls)
            if len(content) >= 20000 or len(content.encode()) >= 1_000_000:
                raise ValueError("排版后正文超过微信限制")
            thumb = _request("material/add_material", token, params={"type": "image"},
                             image=photo)["media_id"]
            article = {"article_type": "news", "title": item["title"], "content": content,
                       "thumb_media_id": thumb}
            uncertain = True
            media_id = _request("draft/add", token, data={"articles": [article]})["media_id"]
            verify(token, media_id, item["title"], content, thumb)
    except Exception as exc:
        if isinstance(exc, Rejected) and not media_id:
            uncertain = False
        error = str(exc) if isinstance(exc, ValueError) else "微信响应异常"
        status = "待核对" if uncertain else "失败"
        if uncertain:
            error += "，请先人工核对微信草稿箱，未重复提交"
        with db.connect() as conn:
            conn.execute("UPDATE workbench_delivery SET status=?,error=?,media_id=? WHERE id=?",
                         (status, error, media_id, item_id))
        raise ValueError(error) from None
    with db.connect() as conn:
        conn.execute("UPDATE workbench_delivery SET status='已回查',media_id=? WHERE id=?",
                     (media_id, item_id))
        conn.execute("UPDATE workbench_item SET draft_saved=1 WHERE id=? AND revision=?",
                     (item_id, revision))
    return {"ok": True, "media_id": media_id}
