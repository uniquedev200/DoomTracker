import datetime
import ipaddress
import json
import os
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
STATIC_DIR = BASE_DIR / "static"
CERTS_DIR = BASE_DIR / "certs"
CERT_FILE = CERTS_DIR / "cert.pem"
KEY_FILE = CERTS_DIR / "key.pem"
CERT_IP_META = CERTS_DIR / "lan_ip.txt"
CAPTURES_LOG = BASE_DIR / "captures.log"

PORT = 8443


def get_lan_ip() -> str:
    """Detect the primary LAN IPv4 address of this machine."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


def ensure_self_signed_cert(lan_ip: str) -> None:
    """Generate a self-signed TLS certificate for localhost + LAN IP if missing or IP changed."""
    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    cached_ip = CERT_IP_META.read_text(encoding="utf-8").strip() if CERT_IP_META.exists() else ""

    if CERT_FILE.exists() and KEY_FILE.exists() and cached_ip == lan_ip:
        return

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "IN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Latveria Battleworld Command"),
            x509.NameAttribute(NameOID.COMMON_NAME, lan_ip),
        ]
    )

    san_entries: List[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    try:
        ip_obj = ipaddress.ip_address(lan_ip)
        if lan_ip != "127.0.0.1":
            san_entries.append(x509.IPAddress(ip_obj))
    except ValueError:
        pass

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )

    KEY_FILE.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    CERT_FILE.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    CERT_IP_META.write_text(lan_ip, encoding="utf-8")
    print(f"[TLS] Generated self-signed HTTPS certificate for {lan_ip}")


def load_config() -> Dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise HTTPException(status_code=500, detail="config.json not found")
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def save_config(data: Dict[str, Any]) -> None:
    CONFIG_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


app = FastAPI(title="DOOM-TRACER // BATTLEWORLD RELIC HUNT")

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class ConfigUpdate(BaseModel):
    team_id: Optional[str] = None
    target_lat: Optional[float] = None
    target_lng: Optional[float] = None
    zone_radii_meters: Optional[List[int]] = None
    ble_device_name: Optional[str] = None
    ble_service_uuid: Optional[str] = None
    level_codes: Optional[Dict[str, str]] = None


class FoundPayload(BaseModel):
    team_id: str
    timestamp: str
    rssi: Optional[int] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    distance_meters: Optional[int] = None
    proximity_state: Optional[str] = None
    source: Optional[str] = "BLE"


@app.get("/")
async def serve_portal() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return FileResponse(
        path=str(index_path),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.get("/api/config")
async def get_config() -> JSONResponse:
    return JSONResponse(content=load_config(), headers={"Cache-Control": "no-store"})


@app.post("/api/config")
async def update_config(payload: ConfigUpdate) -> JSONResponse:
    cfg = load_config()
    if payload.team_id is not None:
        cfg["team_id"] = payload.team_id
    if payload.target_lat is not None:
        cfg["target_lat"] = round(payload.target_lat, 7)
    if payload.target_lng is not None:
        cfg["target_lng"] = round(payload.target_lng, 7)
    if payload.zone_radii_meters is not None and len(payload.zone_radii_meters) == 3:
        cfg["zone_radii_meters"] = payload.zone_radii_meters
    if payload.ble_device_name is not None:
        cfg["ble_device_name"] = payload.ble_device_name
    if payload.ble_service_uuid is not None:
        cfg["ble_service_uuid"] = payload.ble_service_uuid
    if payload.level_codes is not None:
        cfg.setdefault("level_codes", {}).update(payload.level_codes)

    save_config(cfg)
    print(
        f"[CONFIG UPDATED] Target=({cfg['target_lat']}, {cfg['target_lng']}) "
        f"Team={cfg['team_id']} BLE={cfg['ble_device_name']}"
    )
    return JSONResponse(content={"ok": True, "config": cfg})


@app.post("/api/found")
async def mark_relic_found(payload: FoundPayload) -> JSONResponse:
    banner = (
        "\n"
        "============================================================\n"
        "  [RELIC SIGNAL CAPTURED] FIELD PING RECEIVED\n"
        "------------------------------------------------------------\n"
        f"  TEAM ID        : {payload.team_id}\n"
        f"  TIMESTAMP      : {payload.timestamp}\n"
        f"  FINAL RSSI     : {payload.rssi} dBm ({payload.proximity_state or 'N/A'})\n"
        f"  SIGNAL SOURCE  : {payload.source}\n"
        f"  GPS COORDS     : {payload.lat}, {payload.lng} (dist={payload.distance_meters}m)\n"
        "  NEXT STEP      : TEAM MUST RETRIEVE RELIC, RETURN TO\n"
        "                   CENTRAL SERVER, PLUG IN & ENTER OVERRIDE KEY\n"
        "============================================================\n"
    )
    print(banner, flush=True)

    log_entry = {
        "team_id": payload.team_id,
        "timestamp": payload.timestamp,
        "rssi": payload.rssi,
        "lat": payload.lat,
        "lng": payload.lng,
        "distance_meters": payload.distance_meters,
        "proximity_state": payload.proximity_state,
        "source": payload.source,
    }
    with CAPTURES_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry) + "\n")

    return JSONResponse(
        content={
            "ok": True,
            "status": "RETRIEVE_AND_RETURN",
            "message": (
                "Relic signal logged. Retrieve the physical relic, return to the "
                "Central Server, plug it in, and enter your override key."
            ),
        }
    )


if __name__ == "__main__":
    lan_ip = get_lan_ip()
    ensure_self_signed_cert(lan_ip)

    print("\n" + "=" * 62)
    print("  DOOM-TRACER // BATTLEWORLD RELIC HUNT LAN SERVER")
    print("=" * 62)
    print(f"  Phone URL (LAN) : https://{lan_ip}:{PORT}")
    print(f"  Local URL       : https://localhost:{PORT}")
    print("  NOTE: Accept the self-signed HTTPS warning on your phone")
    print("        (Advanced -> Proceed) to enable GPS & Web Bluetooth.")
    print("=" * 62 + "\n")

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=PORT,
        ssl_certfile=str(CERT_FILE),
        ssl_keyfile=str(KEY_FILE),
        log_level="info",
    )
