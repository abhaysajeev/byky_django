"""RMS -> ERPNext sample (26 Nov 2026): what is sent and how each reply is read,
against a local stand-in for byky_app.rms_inbound."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from apps.integrations import outbound
from apps.integrations.models import ErpnextOutbound, OutboundStatus

SEEN = []
REPLY = {"code": 200, "body": {"message": {"status": "received", "name": "RMS-VT-00001"}}}


class FakeErpnext(BaseHTTPRequestHandler):
    def do_POST(self):                                   # noqa: N802 -- http.server's name
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        self.send_response(REPLY["code"])
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(REPLY["body"]).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def erpnext(settings):
    server = HTTPServer(("127.0.0.1", 0), FakeErpnext)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings.ERPNEXT_BASE_URL = f"http://127.0.0.1:{server.server_port}"
    settings.ERPNEXT_API_KEY, settings.ERPNEXT_API_SECRET = "key", "secret"
    SEEN.clear()
    yield SEEN
    server.shutdown()


def stored(kind, ref, data):
    return ErpnextOutbound.objects.create(
        event_id="8c4a6f6e-1a1b-4c3d-9e8f-0a1b2c3d4e5f", kind=kind, ref=ref,
        payload={"event_id": "8c4a6f6e-1a1b-4c3d-9e8f-0a1b2c3d4e5f", "action": "create", "sent_at": "", "data": data})


@pytest.mark.django_db
def test_a_transfer_reaches_the_endpoint_with_the_token(erpnext):
    REPLY.update(code=200, body={"message": {"status": "received", "name": "RMS-VT-00001"}})
    row = stored("vehicle_transfer", "RMS-VT-00001", {"transfer_id": "RMS-VT-00001", "vehicle_number": "BIKE-1",
                                                      "source_branch": "A", "target_branch": "B"})
    outbound.send(row)

    [call] = erpnext
    assert call["path"] == "/api/method/byky_app.rms_inbound.vehicle_transfer_request"
    assert call["auth"] == "token key:secret"
    assert call["body"]["action"] == "create" and call["body"]["data"]["transfer_id"] == "RMS-VT-00001"
    assert call["body"]["sent_at"]
    assert (row.status, row.erp_name, row.http_status, row.attempts) == (OutboundStatus.DELIVERED, "RMS-VT-00001", 200, 1)


@pytest.mark.django_db
def test_duplicate_counts_as_delivered_and_a_422_is_not_retried(erpnext):
    REPLY.update(code=200, body={"message": {"status": "duplicate", "name": "RMS-SRV-X-1", "erp_status": "Open"}})
    row = stored("service_request", "RMS-SRV-X-1", {"service_id": "RMS-SRV-X-1", "vehicle_number": "BIKE-1"})
    assert outbound.send(row).status == OutboundStatus.DELIVERED

    REPLY.update(code=422, body={"status": "rejected", "errors": ["Vehicle NOPE does not exist in ERPNext."]})
    row.status = OutboundStatus.PENDING
    outbound.send(row)
    assert (row.status, row.last_error) == (OutboundStatus.REJECTED, "Vehicle NOPE does not exist in ERPNext.")


@pytest.mark.django_db
def test_busy_or_down_is_retried_with_the_same_event_id(erpnext, settings):
    REPLY.update(code=503, body={"status": "error"})
    row = stored("service_request", "RMS-SRV-X-2", {"service_id": "RMS-SRV-X-2", "vehicle_number": "BIKE-1"})
    with pytest.raises(outbound.Retry):
        outbound.send(row)
    assert row.status == OutboundStatus.PENDING and row.attempts == 1

    settings.ERPNEXT_BASE_URL = "http://127.0.0.1:9"                  # nothing listens: network error
    with pytest.raises(outbound.Retry):
        outbound.send(row)
    assert row.attempts == 2 and erpnext[0]["body"]["event_id"] == row.payload["event_id"]
