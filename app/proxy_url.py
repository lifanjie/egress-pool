from urllib.parse import quote

from app.models import ProxyNode


def build_proxy_url(node: ProxyNode) -> str:
    """Build the proxy endpoint URL, including URL-encoded credentials.

    The result may contain credentials. Never write it to logs or expose it
    through admin endpoints.
    """

    credentials = ""
    if node.username:
        credentials = quote(node.username, safe="")
        if node.password:
            credentials += ":" + quote(node.password, safe="")
        credentials += "@"

    host = node.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{node.protocol.value}://{credentials}{host}:{node.port}"
