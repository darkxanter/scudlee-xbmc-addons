"""Local-only XML bridge between persistent Python preferences and the XML scraper."""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import re

from title_overrides import PORT, TitleOverrides


class TitleHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def setup(self):
        self.request.settimeout(2)
        super().setup()

    def do_GET(self):
        match = re.fullmatch(r"/anidb-title/([0-9]{1,12})", self.path)
        if not match:
            self.send_error(404)
            return
        try:
            body = self.server.overrides.response(match.group(1))
        except (OSError, ValueError, TypeError, AttributeError):
            # An unreadable preference must not fail ordinary metadata scraping.
            body = b"<anidb-title-override></anidb-title-override>"
        self.send_response(200)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


class TitleServer(HTTPServer):
    allow_reuse_address = True

    def __init__(self, overrides, port=PORT):
        self.overrides = overrides
        super().__init__(("127.0.0.1", port), TitleHandler)
        self.timeout = 0.25


def run():
    import xbmc
    import xbmcaddon
    import xbmcvfs

    addon = xbmcaddon.Addon()
    overrides = TitleOverrides(Path(xbmcvfs.translatePath(addon.getAddonInfo("profile"))))
    monitor = xbmc.Monitor()
    try:
        with TitleServer(overrides) as server:
            xbmc.log("AniDB: local title override service started", xbmc.LOGINFO)
            while not monitor.abortRequested():
                server.handle_request()
    except OSError as error:
        xbmc.log(f"AniDB: title override service unavailable: {error}", xbmc.LOGERROR)


if __name__ == "__main__":
    run()
