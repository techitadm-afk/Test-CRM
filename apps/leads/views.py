from django.http import StreamingHttpResponse, JsonResponse
from django.contrib.admin.views.decorators import staff_member_required
from django.conf import settings
from urllib.parse import urlparse, quote, unquote
import os
import requests

@staff_member_required
def audio_proxy(request):
    """
    Proxy an audio URL through an external proxy server and stream the response.
    """
    target_url = '='.join(request.get_full_path().split('=')[1:])
    if not target_url:
        return JsonResponse({'error': 'Missing `url` parameter'}, status=400)

    parsed = urlparse(target_url)
    if not parsed.scheme.startswith('http'):
        return JsonResponse({'error': 'Invalid URL scheme'}, status=400)

    whitelist = getattr(settings, 'AUDIO_PROXY_WHITELIST', [])
    if isinstance(whitelist, str):
        whitelist = [whitelist]
    allowed_hosts = {str(host).strip().lower() for host in whitelist if str(host).strip()}
    # Exact host match: a plain string check would let any host that is a substring through.
    if not allowed_hosts or (parsed.hostname or '').lower() not in allowed_hosts:
        return JsonResponse({'error': 'URL host not allowed'}, status=400)

    proxy_host = getattr(settings, 'AUDIO_PROXY_HOST', '')
    proxy_port = getattr(settings, 'AUDIO_PROXY_PORT', '')
    proxy_user = getattr(settings, 'AUDIO_PROXY_USERNAME', '')
    proxy_pass = getattr(settings, 'AUDIO_PROXY_PASSWORD', '')

    if not all([proxy_host, proxy_port, proxy_user, proxy_pass]):
        return JsonResponse({'error': 'Audio proxy is not configured'}, status=502)

    # Build request arguments based on optional proxy configuration
    request_kwargs = {
        "stream": True,
        "timeout": getattr(settings, "AUDIO_PROXY_TIMEOUT", 30),
    }

    # If a proxy host/port is configured, route through it; otherwise call target directly.
    if proxy_host and proxy_port:
        proxy_url = f"http://{proxy_user}:{proxy_pass}@{proxy_host}:{proxy_port}"
        request_kwargs["proxies"] = {"http": proxy_url, "https": proxy_url}

    try:
        upstream = requests.get(target_url, **request_kwargs)
        upstream.raise_for_status()
    except requests.RequestException as exc:
        return JsonResponse({"error": str(exc)}, status=502)

    # The endpoint always returns audio/mpeg regardless of upstream content type, per user request.
    content_type = 'audio/mp3'
    return StreamingHttpResponse(
        upstream.iter_content(chunk_size=8192),
        content_type=content_type,
        status=upstream.status_code,
    )
