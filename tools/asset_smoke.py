"""Check the two page dependencies against independent checkout digests."""
import hashlib
import http.client
import sys


def request(method, path):
    conn = http.client.HTTPConnection("127.0.0.1", 7860, timeout=3)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, resp.headers.get_content_type(), resp.read(1024 * 1024 + 1)
    finally:
        conn.close()


def check(css_sha, js_sha):
    for suffix, media_type, digest in (("css", "text/css", css_sha),
                                       ("js", "text/javascript", js_sha)):
        path = "/szl-space-hologram." + suffix
        for method in ("GET", "HEAD"):
            status, mime, body = request(method, path)
            if status != 200 or mime != media_type:
                raise ValueError(f"{method} {path} failed status or MIME check")
            if method == "GET" and (not body or hashlib.sha256(body).hexdigest() != digest):
                raise ValueError(f"{path} differs from the checkout")
            if method == "HEAD" and body:
                raise ValueError(f"HEAD {path} unexpectedly returned bytes")
    for path in ("/app.py", "/static/index.html", "/szl-space-hologram.txt"):
        if request("GET", path)[0] != 404:
            raise ValueError(f"unexpected file exposure at {path}")


if __name__ == "__main__":
    check(*sys.argv[1:])
    print("viewer assets verified")
