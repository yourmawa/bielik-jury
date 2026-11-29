"""Test-only bridge to the EUDI Reference Implementation remote verifier."""
import base64
import json
import os
import secrets
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

REFERENCE_VERIFIER = "https://verifier-backend.eudiw.dev"
PID_NAMESPACE = "eu.europa.ec.eudi.pid.1"
QUERY_ID = "pid_name"


class EudiError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class EudiVerifier:
    def __init__(self, base_url=None, intended_use=None, opener=urlopen, clock=time.monotonic):
        self.base_url = (base_url or os.getenv("EUDI_VERIFIER_URL", REFERENCE_VERIFIER)).rstrip("/")
        parsed = urlsplit(self.base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("EUDI_VERIFIER_URL must be an HTTPS service URL.")
        self.intended_use = intended_use or os.getenv("EUDI_INTENDED_USE", "TEST-01")
        self.opener = opener
        self.clock = clock
        self.sessions = {}
        self.lock = threading.Lock()
        self.lifetime = 300

    def _cleanup(self):
        now = self.clock()
        for key in list(self.sessions):
            if self.sessions[key]["expires"] <= now:
                del self.sessions[key]

    def _remote(self, path, payload=None, accept="application/json"):
        headers = {"Accept": accept}
        bearer = os.getenv("EUDI_VERIFIER_TOKEN", "")
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode()
        request = Request(self.base_url + path, data=data, headers=headers)
        try:
            with self.opener(request, timeout=25) as response:
                body = response.read(2_000_001)
                if len(body) > 2_000_000:
                    raise EudiError("Odpowiedź usługi testowej jest zbyt duża.")
                return response.status, response.headers, body
        except HTTPError as error:
            return error.code, error.headers, error.read(8192)
        except (URLError, TimeoutError, OSError) as error:
            raise EudiError("Usługa testowa EUDI nie odpowiada. Spróbuj ponownie.") from error

    def start(self):
        with self.lock:
            self._cleanup()
            if len(self.sessions) >= 100:
                raise EudiError("Zbyt wiele otwartych testów. Spróbuj później.", 429)
        payload = {
            "dcql_query": {
                "credentials": [{
                    "id": QUERY_ID,
                    "format": "mso_mdoc",
                    "meta": {"doctype_value": PID_NAMESPACE},
                    "claims": [{"path": [PID_NAMESPACE, field]} for field in ("given_name", "family_name")],
                }],
                "credential_sets": [{
                    "options": [[QUERY_ID]],
                    "purpose": "Test połączenia z portfelem. Użyj wyłącznie danych fikcyjnych.",
                }],
            },
            "nonce": secrets.token_urlsafe(32),
            "jar_mode": "by_reference",
            "profile": "openid4vp",
            "intended_use_id": self.intended_use,
            "authorization_request_scheme": "eudi-openid4vp",
        }
        status, headers, image = self._remote("/ui/presentations/v2", payload, "image/png")
        if status != 200:
            raise EudiError("Usługa EUDI odrzuciła utworzenie testu. Sprawdź dostępność usługi i konfigurację intended use.")
        transaction = headers.get("Transaction-Id", "")
        wallet_uri = headers.get("Authorization-Request-Uri", "")
        if (not transaction or len(transaction) > 512
                or urlsplit(wallet_uri).scheme not in ("eudi-openid4vp", "openid4vp")
                or len(wallet_uri) > 8192 or not image.startswith(b"\x89PNG\r\n\x1a\n")):
            raise EudiError("Usługa zwróciła niezgodny format kodu QR. Sprawdź wersję API verifiera.")
        token = secrets.token_urlsafe(32)
        with self.lock:
            self._cleanup()
            if len(self.sessions) >= 100:
                raise EudiError("Zbyt wiele otwartych testów. Spróbuj później.", 429)
            self.sessions[token] = {
                "transaction": transaction, "expires": self.clock() + self.lifetime,
                "lock": threading.Lock(), "result": None,
            }
        return {
            "session": token, "wallet_uri": wallet_uri,
            "qr": "data:image/png;base64," + base64.b64encode(image).decode(),
            "expires_in": self.lifetime, "service": urlsplit(self.base_url).hostname,
            "status": "pending",
        }

    def poll(self, token):
        if not isinstance(token, str):
            raise EudiError("Nieprawidłowy test.", 400)
        with self.lock:
            self._cleanup()
            session = self.sessions.get(token)
        if session is None:
            raise EudiError("Test wygasł lub został zamknięty. Utwórz nowy kod QR.", 410)
        with session["lock"]:
            if session["result"] is not None:
                return session["result"]
            status, _, body = self._remote("/ui/presentations/" + quote(session["transaction"], safe=""))
            try:
                result = json.loads(body)
            except (ValueError, TypeError) as error:
                raise EudiError("Nie udało się odczytać odpowiedzi usługi testowej.") from error
            if not isinstance(result, dict):
                raise EudiError("Niezgodny format odpowiedzi usługi testowej.")
            if status == 400 and result.get("error") == "PresentationNotSubmitted":
                return {"status": "pending"}
            if status == 404:
                raise EudiError("Zapytanie wygasło w usłudze EUDI. Utwórz nowy kod QR.", 410)
            if status != 200:
                raise EudiError("Nie udało się sprawdzić odpowiedzi portfela.")
            if result.get("error"):
                terminal = {"status": "declined" if result["error"] == "access_denied" else "failed"}
            else:
                presentations = result.get("vp_token")
                tokens = presentations.get(QUERY_ID) if isinstance(presentations, dict) else None
                if not isinstance(tokens, list) or not tokens or not all(isinstance(item, str) and item for item in tokens):
                    raise EudiError("Verifier nie zwrócił odpowiedzi na oczekiwane zapytanie PID.")
                # The remote verifier processes presentations. The prototype receives only a status.
                terminal = {"status": "completed", "service": urlsplit(self.base_url).hostname}
            with self.lock:
                if self.sessions.get(token) is not session or session["expires"] <= self.clock():
                    self.sessions.pop(token, None)
                    raise EudiError("Test wygasł lub został zamknięty.", 410)
                session["result"] = terminal
            return terminal

    def close(self, token):
        if not isinstance(token, str):
            raise EudiError("Nieprawidłowy test.", 400)
        with self.lock:
            self.sessions.pop(token, None)
        return {"status": "closed"}
