"""Read a bounded sample of a public HTTPS resource for movie stream verification."""
import http.client
import ipaddress
import queue
import re
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit


_TLS = ssl.create_default_context()
_DNS_SLOTS = threading.BoundedSemaphore(8)
_PAGE_LIMIT = 2 * 1024 * 1024


@dataclass(frozen=True)
class PublicPage:
    url: str
    content_type: str
    body: bytes


def _public_address(value):
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped or address.sixtofour or address.teredo or address in _NAT64:
            return False
    return address.is_global and not (address.is_reserved or address.is_multicast)


_NAT64 = ipaddress.ip_network('64:ff9b::/96')


def public_https_url(url):
    if (not isinstance(url, str) or len(url) > 4096 or '\\' in url
            or any(char.isspace() or not char.isprintable() for char in url)):
        raise ValueError('Invalid website URL')
    parts = urlsplit(url)
    if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.port not in (None, 443)):
        raise ValueError('A public HTTPS website is required')
    host = parts.hostname.rstrip('.').encode('idna').decode('ascii').lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if ('.' not in host or len(host) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                for label in host.split('.')) or host.endswith(('.local', '.localhost', '.internal'))):
            raise ValueError('Invalid public hostname') from None
    else:
        if '%' in host or not _public_address(address):
            raise ValueError('Non-public address')
        if address.version == 6:
            host = '[' + host + ']'
    return urlunsplit(('https', host, quote(parts.path or '/', safe="/%:@-._~!$&'()*+,;="),
                       quote(parts.query, safe="/?:@-._~!$&'()*+,;=%"), ''))


def _remaining(deadline, cancelled):
    if cancelled() or time.monotonic() >= deadline:
        raise TimeoutError('Page verification stopped')
    return max(.01, deadline - time.monotonic())


def _resolve(host, deadline, cancelled):
    # OS name resolution has no portable timeout. Limit pending resolvers even
    # if the OS takes longer than the search budget to return.
    if not _DNS_SLOTS.acquire(blocking=False):
        raise OSError('Website lookup busy')
    result = queue.Queue(maxsize=1)

    def resolve():
        try:
            result.put(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP))
        except OSError as error:
            result.put(error)
        finally:
            _DNS_SLOTS.release()

    threading.Thread(target=resolve, daemon=True).start()
    while True:
        try:
            answers = result.get(timeout=min(.2, _remaining(deadline, cancelled)))
            break
        except queue.Empty:
            continue
    if isinstance(answers, OSError):
        raise answers
    if not answers or any(not _public_address(row[4][0]) for row in answers):
        raise ValueError('Website resolves outside the public internet')
    return answers


@contextmanager
def _connection(host, deadline, cancelled):
    answers = _resolve(host, deadline, cancelled)
    for index, (family, kind, protocol, _, peer) in enumerate(answers):
        raw = socket.socket(family, kind, protocol)
        try:
            raw.settimeout(min(3, _remaining(deadline, cancelled)))
            raw.connect(peer)
            raw.settimeout(_remaining(deadline, cancelled))
            tls = _TLS.wrap_socket(raw, server_hostname=host)
            break
        except OSError:
            if index == len(answers) - 1:
                raise
        finally:
            raw.close()
    # Keep the original TLS socket open until the response body is consumed.
    # shutdown also interrupts a server trickling headers below the socket timeout.
    conn = http.client.HTTPSConnection(host)
    conn.auto_open = False
    conn.sock = tls
    done = threading.Event()

    def interrupt():
        while not done.wait(.1):
            if cancelled() or time.monotonic() >= deadline:
                try:
                    tls.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return

    watcher = threading.Thread(target=interrupt, daemon=True)
    watcher.start()
    try:
        yield conn
    finally:
        done.set()
        conn.close()
        tls.close()


def fetch_public_page(url, *, deadline=None, cancelled=None):
    deadline = min(deadline if deadline is not None else float('inf'), time.monotonic() + 10)
    cancelled = cancelled or (lambda: False)
    seen = set()
    for _ in range(5):
        url = public_https_url(url)
        if url in seen:
            raise ValueError('Website redirect loop')
        seen.add(url)
        parts = urlsplit(url)
        with _connection(parts.hostname, deadline, cancelled) as conn:
            target = urlunsplit(('', '', parts.path, parts.query, ''))
            conn.request('GET', target, headers={'User-Agent': 'CinemaParadiso/3.1 (Movie stream lookup)',
                                                 'Accept-Encoding': 'identity', 'Connection': 'keep-alive'})
            try:
                response = conn.getresponse()
            except http.client.HTTPException as error:
                raise OSError('Invalid website response') from error
            with response:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader('Location', '')
                    if not location:
                        raise ValueError('Missing redirect destination')
                    url = urljoin(url, location)
                    continue
                if response.status not in (200, 206):
                    raise ValueError('Website did not return a usable resource')
                if response.getheader('Content-Encoding', 'identity').lower() != 'identity':
                    raise ValueError('Unsupported website encoding')
                mime = response.headers.get_content_type().lower()
                is_media = mime.startswith('video/') or mime == 'application/octet-stream'
                try:
                    body = response.read(8192 if is_media else _PAGE_LIMIT + 1)
                except http.client.HTTPException as error:
                    raise OSError('Incomplete website response') from error
                _remaining(deadline, cancelled)
                if len(body) > _PAGE_LIMIT:
                    raise ValueError('Website exceeds verification size limit')
                return PublicPage(url, mime, body)
    raise ValueError('Too many website redirects')

