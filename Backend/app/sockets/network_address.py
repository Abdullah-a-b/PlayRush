"""توحيد عنوان الاتصال قبل استخدامه في المطابقة."""
from ipaddress import ip_address, ip_network


def normalize_address(value):
    value = str(value or "").strip()
    if value.startswith("[") and "]" in value:
        value = value[1:value.index("]")]
    elif value.count(":") == 1 and "." in value and value.rsplit(":", 1)[1].isdigit():
        value = value.rsplit(":", 1)[0]
    try:
        addr = ip_address(value)
    except ValueError:
        return None
    return str(getattr(addr, "ipv4_mapped", None) or addr)


def connection_address(environ):
    # الوكيل الأمامي يضيف عنوان اتصال العميل في نهاية السلسلة.
    forwarded = environ.get("HTTP_X_FORWARDED_FOR", "")
    peer = environ.get("asgi.scope", {}).get("client") or ()
    return (normalize_address(forwarded.rsplit(",", 1)[-1])
            or normalize_address(environ.get("REMOTE_ADDR"))
            or normalize_address(peer[0] if peer else None) or "unknown")


def network_key(value):
    addr = normalize_address(value)
    if addr and ":" in addr:
        return str(ip_network(addr + "/64", strict=False))
    return addr
