"""Server-side SSH entry point. Only the server reads WeChat credentials."""

import base64
import html
import http.client
import json
import secrets
import sys
from pathlib import Path
from urllib.parse import urlencode


class Refused(Exception):
    pass


def call(endpoint, token=None, document=None, photo=None):
    query = {"access_token": token} if token else {}
    headers, body = {}, None
    if photo is not None:
        boundary = secrets.token_hex(24)
        if endpoint == "material/add_material":
            query["type"] = "image"
        headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
        body = (("--" + boundary + '\r\nContent-Disposition: form-data; name="media"; '
                 'filename="photo.jpg"\r\nContent-Type: image/jpeg\r\n\r\n').encode()
                + photo + ("\r\n--" + boundary + "--\r\n").encode())
    elif document is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        body = json.dumps(document, ensure_ascii=False).encode()
    path = "/cgi-bin/" + endpoint + ("?" + urlencode(query) if query else "")
    conn = http.client.HTTPSConnection("api.weixin.qq.com", timeout=35)
    try:
        conn.request("GET" if body is None else "POST", path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise IOError()
        result = json.loads(response.read().decode())
    finally:
        conn.close()
    code = result.get("errcode")
    if isinstance(code, int) and code:
        raise Refused("微信 {} 错误 {}".format(endpoint, code))
    return result


def credentials(appid):
    path = Path(__file__).resolve().with_name("wechat-mp-credentials.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        values = {k.lower().replace("_", ""): v.strip() for k, v in data.items()
                  if isinstance(v, str)}
    except Exception:
        raise Refused("无法解析服务器微信凭据文件")
    if not appid or appid != values.get("appid"):
        raise Refused("服务器 AppID 与工作台不一致")
    secret = values.get("appsecret") or values.get("secret")
    if secret:
        result = call("stable_token", document={"grant_type": "client_credential",
                                                "appid": appid, "secret": secret,
                                                "force_refresh": False})
        return result["access_token"], "stable"
    token = values.get("accesstoken") or values.get("token")
    if not token:
        raise Refused("服务器缺少 AppSecret 或 access_token")
    return token, "static"


def image(value):
    raw = base64.b64decode(value, validate=True)
    if len(raw) >= 1000000 or not raw.startswith(b"\xff\xd8"):
        raise Refused("图片格式或大小不符合要求")
    return raw


def handle(request):
    status = {"stage": "准备"}
    try:
        action = request["action"]
        if action not in ("check", "draft"):
            raise Refused("未知操作")
        token, mode = credentials(request["appid"])
        status["mode"] = mode
        if action == "check":
            count = call("draft/count", token)["total_count"]
            return dict(status, ok=isinstance(count, int))
        title, content = request["title"], request["content"]
        if (not 1 <= len(title) <= 32 or not 0 < len(content) < 20000
                or len(request["figures"]) > 2):
            raise Refused("稿件长度或配图数量不符合要求")
        cover = image(request["cover"])
        photos = [image(value) for value in request["figures"]]
        status["stage"] = "上传配图"
        for index, photo in enumerate(photos):
            url = call("media/uploadimg", token, photo=photo)["url"]
            if not url.startswith(("https://", "http://")):
                raise Refused("微信未返回图片地址")
            content = content.replace('src="figure-{}"'.format(index),
                                      'src="{}"'.format(html.escape(url)))
        if len(content) >= 20000:
            raise Refused("排版后正文过长")
        status["stage"] = "上传封面"
        thumb = call("material/add_material", token, photo=cover)["media_id"]
        if not thumb:
            raise Refused("微信未返回封面编号")
        article = {"article_type": "news", "title": title, "content": content,
                   "thumb_media_id": thumb}
        status["stage"] = "新增草稿"
        media_id = call("draft/add", token, {"articles": [article]})["media_id"]
        if not media_id:
            raise IOError()
        status.update(stage="回查", media_id=media_id)
        news = call("draft/get", token, {"media_id": media_id})["news_item"]
        if len(news) != 1:
            raise Refused("回查草稿数量不符")
        saved = {k: news[0][k] for k in ("title", "content", "thumb_media_id")}
        return dict(status, ok=True, saved=saved, thumb=thumb)
    except Refused as exc:
        return dict(status, error=str(exc), uncertain=bool(status.get("media_id")))
    except Exception:
        return dict(status, error="服务器{}时未得到有效响应".format(status["stage"]),
                    uncertain=status["stage"] in ("新增草稿", "回查"))


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(4500001)
        if len(raw) > 4500000:
            raise ValueError()
        response = handle(json.loads(raw.decode()))
    except Exception:
        response = {"error": "无效的草稿请求"}
    print(json.dumps(response, ensure_ascii=True))
