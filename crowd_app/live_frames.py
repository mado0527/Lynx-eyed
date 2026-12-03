"""Read the camera process's latest processed JPEG over loopback. No camera or ORM."""
from http.client import HTTPConnection, HTTPException
import time

RELAY_HOST = '127.0.0.1'
RELAY_PORT = 18765
MAX_AGE = 3.0
MAX_BYTES = 1024 * 1024


def read_frame():
    connection = HTTPConnection(RELAY_HOST, RELAY_PORT, timeout=0.8)
    try:
        connection.request('GET', '/frame', headers={'X-Lynx-Reader': 'django'})
        response = connection.getresponse()
        if response.status != 200 or response.getheader('Content-Type') != 'image/jpeg':
            return None
        size = int(response.getheader('Content-Length', '0'))
        if not 0 < size <= MAX_BYTES:
            return None
        captured = float(response.getheader('X-Lynx-Captured', '0'))
        jpeg = response.read(size)
        age = time.monotonic() - captured  # Same PC, including on Windows.
        if len(jpeg) == size and jpeg.startswith(b'\xff\xd8') and jpeg.endswith(b'\xff\xd9') and 0 <= age < MAX_AGE:
            return jpeg, int((MAX_AGE - age) * 1000)
    except (OSError, HTTPException, ValueError):
        pass
    finally:
        connection.close()
    return None
