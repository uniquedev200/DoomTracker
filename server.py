import datetime
import hashlib
import hmac
import ipaddress
import json
import os
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional

import psycopg
from psycopg.rows import dict_row
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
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

DATABASE_URL = os.getenv(
    "DOOM_DATABASE_URL",
    "postgresql://postgres.quyvoqpgvnllfimexllo:dhurandhar123@aws-0-eu-west-1.pooler.supabase.com:5432/postgres",
)
ADMIN_PASSWORD = os.getenv("DOOM_ADMIN_PASS", "fishnchips")
ADMIN_SECRET = os.getenv("DOOM_ADMIN_SECRET", "latveria-battleworld-secret-2026")

_db_initialized = False


def get_db_conn():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=10)


def ensure_db_ready() -> None:
    global _db_initialized
    if _db_initialized:
        return
    with get_db_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sailboat_targets (
                sailboat_number INTEGER PRIMARY KEY CHECK (sailboat_number BETWEEN 1 AND 5),
                target_lat DOUBLE PRECISION DEFAULT NULL,
                target_lng DOUBLE PRECISION DEFAULT NULL,
                ble_device_name TEXT NOT NULL DEFAULT '',
                ble_service_uuid TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        conn.execute("ALTER TABLE sailboat_targets ALTER COLUMN target_lat DROP NOT NULL")
        conn.execute("ALTER TABLE sailboat_targets ALTER COLUMN target_lng DROP NOT NULL")
        conn.execute("ALTER TABLE sailboat_targets ALTER COLUMN target_lat DROP DEFAULT")
        conn.execute("ALTER TABLE sailboat_targets ALTER COLUMN target_lng DROP DEFAULT")
        conn.execute(
            "UPDATE sailboat_targets SET target_lat = NULL, target_lng = NULL WHERE ABS(target_lat - 13.0775) < 0.0001 AND ABS(target_lng - 80.1972) < 0.0001"
        )
        for boat_num in range(1, 6):
            conn.execute(
                """
                INSERT INTO sailboat_targets (sailboat_number, target_lat, target_lng, ble_device_name, ble_service_uuid)
                VALUES (%s, NULL, NULL, %s, '')
                ON CONFLICT (sailboat_number) DO NOTHING
                """,
                (boat_num, f"BOAT-{boat_num:02d}"),
            )
        conn.commit()
    _db_initialized = True


def make_admin_token() -> str:
    sig = hmac.new(ADMIN_SECRET.encode(), b"doom-tracker-admin", hashlib.sha256).hexdigest()
    return f"admin:{sig}"


def verify_admin_token(token: Optional[str]) -> bool:
    if not token or ":" not in token:
        return False
    expected = make_admin_token()
    return hmac.compare_digest(token, expected)


def require_admin(
    doom_tracker_admin: Optional[str] = Cookie(default=None),
    request: Request = None,
):
    token = doom_tracker_admin
    if not token and request:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:].strip()
    if not verify_admin_token(token):
        raise HTTPException(status_code=401, detail="Admin authentication required")
    return True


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
        return {
            "team_id": "UNREGISTERED",
            "target_lat": None,
            "target_lng": None,
            "zone_radii_meters": [30, 15, 5],
            "ble_device_name": "",
            "ble_service_uuid": "",
            "level_codes": {},
        }
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def save_config(data: Dict[str, Any]) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


app = FastAPI(title="DOOM-TRACER // BATTLEWORLD RELIC HUNT")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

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
    sailboat_number: Optional[int] = None


class AdminLoginPayload(BaseModel):
    password: str


class SailboatTargetUpdate(BaseModel):
    target_lat: float
    target_lng: float
    ble_device_name: Optional[str] = None
    ble_service_uuid: Optional[str] = None


@app.get("/")
async def serve_portal() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return FileResponse(
        path=str(index_path),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.get("/admin")
@app.get("/admin/")
async def serve_admin_portal() -> FileResponse:
    admin_path = STATIC_DIR / "admin.html"
    if not admin_path.exists():
        raise HTTPException(status_code=404, detail="static/admin.html not found")
    return FileResponse(
        path=str(admin_path),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.post("/api/admin/login")
async def admin_login(payload: AdminLoginPayload, response: Response) -> JSONResponse:
    if payload.password != ADMIN_PASSWORD:
        raise HTTPException(status_code=401, detail="Invalid admin password")
    token = make_admin_token()
    resp = JSONResponse(content={"ok": True, "token": token})
    resp.set_cookie(key="doom_tracker_admin", value=token, httponly=True, samesite="lax")
    return resp


@app.get("/api/admin/sailboats")
async def list_sailboats(_: bool = Depends(require_admin)) -> JSONResponse:
    ensure_db_ready()
    with get_db_conn() as conn:
        boats = conn.execute(
            """
            SELECT sailboat_number, target_lat, target_lng, ble_device_name, ble_service_uuid, updated_at
            FROM sailboat_targets
            ORDER BY sailboat_number ASC
            """
        ).fetchall()
        try:
            assigned = conn.execute(
                """
                SELECT id, team_code, team_name, last_ip, sailboat_number, status
                FROM teams
                WHERE sailboat_number IS NOT NULL
                ORDER BY sailboat_number ASC
                """
            ).fetchall()
        except Exception:
            assigned = []

    team_by_boat = {int(t["sailboat_number"]): dict(t) for t in assigned if t.get("sailboat_number")}
    out = []
    for b in boats:
        item = dict(b)
        if item.get("updated_at"):
            item["updated_at"] = item["updated_at"].isoformat()
        item["assigned_team"] = team_by_boat.get(int(item["sailboat_number"]))
        out.append(item)

    return JSONResponse(content={"ok": True, "sailboats": out}, headers={"Cache-Control": "no-store"})


@app.post("/api/admin/sailboat/{sailboat_number}")
async def update_sailboat_target(
    sailboat_number: int,
    payload: SailboatTargetUpdate,
    _: bool = Depends(require_admin),
) -> JSONResponse:
    if sailboat_number < 1 or sailboat_number > 5:
        raise HTTPException(status_code=400, detail="sailboat_number must be between 1 and 5")
    ensure_db_ready()
    lat = round(payload.target_lat, 7)
    lng = round(payload.target_lng, 7)

    with get_db_conn() as conn:
        existing = conn.execute(
            "SELECT ble_device_name, ble_service_uuid FROM sailboat_targets WHERE sailboat_number = %s",
            (sailboat_number,),
        ).fetchone()
        ble_name = (payload.ble_device_name or (existing["ble_device_name"] if existing else f"LATVERIA-RELIC-0{sailboat_number}")).strip()
        ble_uuid = (payload.ble_service_uuid or (existing["ble_service_uuid"] if existing else "4fafc201-1fb5-459e-8fcc-c5c9c331914b")).strip().lower()

        row = conn.execute(
            """
            INSERT INTO sailboat_targets (sailboat_number, target_lat, target_lng, ble_device_name, ble_service_uuid, updated_at)
            VALUES (%s, %s, %s, %s, %s, NOW())
            ON CONFLICT (sailboat_number) DO UPDATE SET
                target_lat = EXCLUDED.target_lat,
                target_lng = EXCLUDED.target_lng,
                ble_device_name = EXCLUDED.ble_device_name,
                ble_service_uuid = EXCLUDED.ble_service_uuid,
                updated_at = NOW()
            RETURNING sailboat_number, target_lat, target_lng, ble_device_name, ble_service_uuid, updated_at
            """,
            (sailboat_number, lat, lng, ble_name, ble_uuid),
        ).fetchone()
        conn.commit()

    out = dict(row)
    if out.get("updated_at"):
        out["updated_at"] = out["updated_at"].isoformat()
    print(f"[SAILBOAT #{sailboat_number} SAVED] ({lat}, {lng}) BLE={ble_name}")
    return JSONResponse(content={"ok": True, "sailboat": out})


@app.get("/api/team-target")
async def get_team_target(
    team: Optional[str] = None,
    boat: Optional[int] = None,
) -> JSONResponse:
    ensure_db_ready()
    resolved_boat = boat
    team_info = None

    with get_db_conn() as conn:
        if team:
            clean_team = team.strip().upper()
            try:
                t_row = conn.execute(
                    """
                    SELECT id, team_code, team_name, last_ip, sailboat_number, status
                    FROM teams
                    WHERE UPPER(team_code) = %s
                    """,
                    (clean_team,),
                ).fetchone()
            except Exception:
                t_row = None

            if t_row:
                team_info = dict(t_row)
                if t_row.get("sailboat_number"):
                    resolved_boat = int(t_row["sailboat_number"])

        if not resolved_boat or resolved_boat < 1 or resolved_boat > 5:
            resolved_boat = 1

        sb_row = conn.execute(
            """
            SELECT sailboat_number, target_lat, target_lng, ble_device_name, ble_service_uuid, updated_at
            FROM sailboat_targets
            WHERE sailboat_number = %s
            """,
            (resolved_boat,),
        ).fetchone()

    if not sb_row:
        raise HTTPException(status_code=404, detail=f"Sailboat #{resolved_boat} not found in DB")

    lat_val = float(sb_row["target_lat"]) if sb_row["target_lat"] is not None else None
    lng_val = float(sb_row["target_lng"]) if sb_row["target_lng"] is not None else None
    registered = lat_val is not None and lng_val is not None

    result = {
        "ok": True,
        "sailboat_number": int(sb_row["sailboat_number"]),
        "registered": registered,
        "target_lat": lat_val,
        "target_lng": lng_val,
        "message": None if registered else "Location not registered",
        "team_code": team_info["team_code"] if team_info else (team.strip().upper() if team else f"BOAT-{resolved_boat:02d}"),
        "team_name": team_info["team_name"] if team_info else None,
        "last_ip": team_info["last_ip"] if team_info else None,
    }
    return JSONResponse(content=result, headers={"Cache-Control": "no-store"})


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
        f"  TEAM ID        : {payload.team_id} (BOAT #{payload.sailboat_number or '?'})\n"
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
        "sailboat_number": payload.sailboat_number,
        "timestamp": payload.timestamp,
        "rssi": payload.rssi,
        "lat": payload.lat,
        "lng": payload.lng,
        "distance_meters": payload.distance_meters,
        "proximity_state": payload.proximity_state,
        "source": payload.source,
    }
    try:
        with CAPTURES_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(log_entry) + "\n")
    except OSError:
        pass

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
    print(f"  Admin URL (LAN) : https://{lan_ip}:{PORT}/admin")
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
