import os
import sys
import asyncio
import datetime
import time
import logging
import json
import re
import base64
import hashlib
import random
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
from contextlib import asynccontextmanager
from typing import Dict, Any, Optional, List, Tuple
from dotenv import load_dotenv

# Ensure local directory is in python search path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import uvicorn
import httpx
from pymongo import MongoClient
from cryptography import x509
from cryptography.hazmat.primitives.serialization import (
    load_pem_private_key,
    load_pem_public_key,
    load_der_private_key,
    Encoding,
    PublicFormat
)

# ==========================================
# 1. CONFIGURATIONS & CONSTANTS
# ==========================================
load_dotenv()
MONGO_URI = os.environ.get("MONGO_URI", "mongodb+srv://mltb-2:mltb-2@cluster0.56sdwsb.mongodb.net")
DB_NAME = os.environ.get("MONGO_DB_NAME", "keybox")
DHAKA_TZ = datetime.timezone(datetime.timedelta(hours=6))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("keybox_service")

# File paths
DATA_DIR = os.path.join(CURRENT_DIR, "data")
STATUS_FILE_PATH = os.path.join(DATA_DIR, "attestation_status.json")
SOFTBAN_FILE_PATH = os.path.join(DATA_DIR, "softban_status.json")
STATIC_DIR = os.path.join(CURRENT_DIR, "static")

# Precompiled regular expressions for performance
RE_WHITESPACE = re.compile(r"\s+")
RE_XML_HEADER = re.compile(r"<\?xml.*?\?>", re.IGNORECASE)
RE_CERT_PEM = re.compile(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.DOTALL)
RE_B64_BLOCK = re.compile(r"(?:[A-Za-z0-9+/]{4}){10,}(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?")
RE_ATTESTATION_XML = re.compile(r"(<\?xml[^>]*\?>\s*)?(<AndroidAttestation\b[\s\S]*?</AndroidAttestation>)", re.IGNORECASE)
RE_KEYBOX_XML = re.compile(r"(<\?xml[^>]*\?>\s*)?(<Keybox\b[\s\S]*?</Keybox>)", re.IGNORECASE)
RE_SOFTWARE_ROOT = re.compile(r"android\s+keystore\s+software\s+attestation\s+root", re.IGNORECASE)
RE_GITHUB_BLOB = re.compile(r"^https?://github\.com/([^/]+)/([^/]+)/blob/(.+)$")
RE_PASTEBIN = re.compile(r"^https?://pastebin\.com/(?!raw/)([a-zA-Z0-9]+)$")

# ==========================================
# 2. DATABASE LAYER
# ==========================================
client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
db = client[DB_NAME]

def serialize_doc(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Maps MongoDB ObjectId to string 'id' for JSON responses."""
    if not doc:
        return None
    d = dict(doc)
    if "_id" in d:
        d["id"] = str(d.pop("_id"))
    return d

def get_now_iso() -> str:
    """Returns current ISO timestamp in UTC+6."""
    return datetime.datetime.now(DHAKA_TZ).isoformat()

def init_db():
    """Initializes collections and indexes."""
    try:
        client.admin.command("ping")
        logger.info("Successfully connected to MongoDB.")
        db.keyboxes.create_index("serial_number", unique=True)
        db.keyboxes.create_index("created_at")
        db.keyboxes.create_index("status")
        db.pif_cache.create_index("device", unique=True)
        db.scraper_config.update_many({}, {"$unset": {"last_results": ""}})
        logger.info("Keybox collections and indexes initialized successfully.")
    except Exception as e:
        logger.error(f"Error initializing MongoDB database: {e}")

# ==========================================
# 3. ROOT DEFINITIONS & CERTIFICATE FINGERPRINTS
# ==========================================
ROOTS_BY_SPKI_SHA256 = {
    "feb2ea7551ee316ed4bb443c8293b884dbfdea40b603ee3e4f4a897e4580fbae": {
        "kind": "hardware",
        "name": "Google Hardware Attestation Root",
        "algorithm": "RSA-4096",
        "is_google_root": True,
        "note": "Classic TEE root (subject serialNumber f92009e853b6b045), RSA-4096. Hardware keyboxes chain to this Google root."
    },
    "3ee44512a1af2beb39c889490c60ea3f82e43f5d5a5532f5ab9419f676cd07ec": {
        "kind": "rkp",
        "name": "Google Key Attestation CA1 (RKP)",
        "algorithm": "ECDSA P-384",
        "is_google_root": True,
        "note": "Remote Key Provisioning root, valid 2025-07-17 to 2035-07-15, ECDSA P-384. Trusted Google RKP root."
    }
}

ROOT_BY_NAME_FALLBACK = {
    "f92009e853b6b045": "feb2ea7551ee316ed4bb443c8293b884dbfdea40b603ee3e4f4a897e4580fbae",
    "key attestation ca1": "3ee44512a1af2beb39c889490c60ea3f82e43f5d5a5532f5ab9419f676cd07ec"
}

KNOX_ROOT_PEM = """-----BEGIN PUBLIC KEY-----
MIGbMBAGByqGSM49AgEGBSuBBAAjA4GGAAQBhbGuLrpql5I2WJmrE5kEVZOo+dgA
46mKrVJf/sgzfzs2u7M9c1Y9ZkCEiiYkhTFE9vPbasmUfXybwgZ2EM30A1ABPd12
4n3JbEDfsB/wnMH1AcgsJyJFPbETZiy42Fhwi+2BCA5bcHe7SrdkRIYSsdBRaKBo
ZsapxB0gAOs0jSPRX5M=
-----END PUBLIC KEY-----"""

KNOWN_SOFTBANNED_SERIALS = {
    "64deaa4d53885472afac267bdbd4a472",
    "09307822e6c6f88cd2f1ab20c37afeb1",
    "9307822e6c6f88cd2f1ab20c37afeb1",
    "134078943617139521927251692639770420338",
    "12214718865605971583567181966175043249"
}

def get_spki_der_and_sha256(pub_key) -> Tuple[bytes, str]:
    """Extracts SubjectPublicKeyInfo DER bytes and computes SHA-256 hex string."""
    spki_der = pub_key.public_bytes(
        encoding=Encoding.DER,
        format=PublicFormat.SubjectPublicKeyInfo
    )
    sha256_hex = hashlib.sha256(spki_der).hexdigest().lower()
    return spki_der, sha256_hex

# ==========================================
# 4. KEYBOX PARSER & VALIDATION LAYER
# ==========================================
def parse_keybox_xml(xml_content: str) -> Dict[str, Any]:
    """Parses Android keybox XML string, extracting device ID, algorithm, private key and cert chain."""
    try:
        cleaned_xml = (xml_content or "").strip()
        if cleaned_xml and not cleaned_xml.startswith("<"):
            try:
                stripped = RE_WHITESPACE.sub("", cleaned_xml)
                pad = len(stripped) % 4
                padded = stripped + ("=" * ((4 - pad) % 4))
                dec = base64.b64decode(padded).decode("utf-8", errors="ignore")
                if any(k in dec for k in ["<AndroidAttestation", "<Keybox", "<CertificateChain", "<?xml"]):
                    cleaned_xml = dec.strip()
            except Exception:
                pass

        cleaned_xml = RE_XML_HEADER.sub("", cleaned_xml).strip()
        root = ET.fromstring(cleaned_xml)
    except Exception as e:
        logger.error(f"XML Parsing Exception: {e}")
        raise ValueError(f"Invalid XML syntax: {str(e)}")

    keybox = None
    if root.tag.endswith("AndroidAttestation"):
        for child in root:
            if child.tag.endswith("Keybox"):
                keybox = child
                break
    elif root.tag.endswith("Keybox"):
        keybox = root

    if not keybox:
        for elem in root.iter():
            if elem.tag.endswith("Keybox"):
                keybox = elem
                break

    if not keybox:
        raise ValueError("Invalid Keybox XML: missing AndroidAttestation/Keybox element structure.")

    device_id = "Unknown"
    for k, v in keybox.attrib.items():
        if k.lower().endswith("deviceid"):
            device_id = v
            break

    key_elems = [e for e in keybox if e.tag.endswith("Key")]
    if not key_elems:
        raise ValueError("Invalid Keybox XML: missing Key element.")

    key_elem = key_elems[0]
    algorithm = "Unknown"
    for k, v in key_elem.attrib.items():
        if k.lower().endswith("algorithm"):
            algorithm = v
            break

    private_key_pem = ""
    cert_chain_elem = None
    for child in key_elem:
        if child.tag.endswith("PrivateKey"):
            private_key_pem = (child.text or "").strip()
        elif child.tag.endswith("CertificateChain"):
            cert_chain_elem = child

    if not cert_chain_elem:
        raise ValueError("Invalid Keybox XML: missing CertificateChain element.")

    cert_pems = []
    for child in cert_chain_elem:
        if child.tag.endswith("Certificate"):
            child_text = (child.text or "").strip()
            if child_text:
                certs_found = [m.group(0).strip() for m in RE_CERT_PEM.finditer(child_text)]
                if not certs_found:
                    base64_only = RE_WHITESPACE.sub("", child_text)
                    if base64_only:
                        certs_found.append(f"-----BEGIN CERTIFICATE-----\n{base64_only}\n-----END CERTIFICATE-----")
                cert_pems.extend(certs_found)

    return {
        "device_id": device_id,
        "algorithm": algorithm,
        "private_key_pem": private_key_pem,
        "cert_pems": cert_pems
    }

def load_private_key_robust(priv_key_str: str, cert_pub_key=None) -> Any:
    """Robustly loads a private key in PEM or base64 DER format."""
    cleaned = priv_key_str.strip()
    if "BEGIN" in cleaned:
        try:
            return load_pem_private_key(cleaned.encode("utf-8"), password=None)
        except Exception:
            pass

    base64_data = RE_WHITESPACE.sub("", cleaned)
    for header in [
        "-----BEGIN RSA PRIVATE KEY-----", "-----END RSA PRIVATE KEY-----",
        "-----BEGIN EC PRIVATE KEY-----", "-----END EC PRIVATE KEY-----",
        "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
    ]:
        base64_data = base64_data.replace(header, "")

    try:
        der_bytes = base64.b64decode(base64_data)
        return load_der_private_key(der_bytes, password=None)
    except Exception:
        pass

    raise ValueError("Could not parse private key format (PEM or raw DER).")

def load_cert_robust(cert_str: str) -> x509.Certificate:
    """Robustly loads an x509 Certificate from PEM string or raw base64 DER bytes."""
    cleaned = cert_str.strip()
    if "BEGIN CERTIFICATE" in cleaned:
        try:
            return x509.load_pem_x509_certificate(cleaned.encode("utf-8"))
        except Exception:
            pass

    base64_data = RE_WHITESPACE.sub("", cleaned)
    for header in ["-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"]:
        base64_data = base64_data.replace(header, "")

    wrapped_pem = "-----BEGIN CERTIFICATE-----\n" + "\n".join([base64_data[i:i+64] for i in range(0, len(base64_data), 64)]) + "\n-----END CERTIFICATE-----"
    try:
        return x509.load_pem_x509_certificate(wrapped_pem.encode("utf-8"))
    except Exception:
        pass

    try:
        der_bytes = base64.b64decode(base64_data)
        return x509.load_der_x509_certificate(der_bytes)
    except Exception as e:
        raise ValueError(f"Could not load certificate in PEM or DER format: {e}")

def check_cert_validity(cert: x509.Certificate) -> Dict[str, Any]:
    """Helper to verify certificate active/expired status against current UTC time."""
    try:
        not_before = cert.not_valid_before_utc
        not_after = cert.not_valid_after_utc
    except AttributeError:
        not_before = cert.not_valid_before.replace(tzinfo=datetime.timezone.utc)
        not_after = cert.not_valid_after.replace(tzinfo=datetime.timezone.utc)

    now_dt = datetime.datetime.now(datetime.timezone.utc)
    return {
        "valid": not_before <= now_dt <= not_after,
        "expired": now_dt > not_after,
        "not_before": not_before,
        "not_after": not_after
    }

def verify_certificate_chain_advanced(certs: List[x509.Certificate]) -> Dict[str, Any]:
    """Advanced verification of certificate signatures up the chain."""
    if len(certs) <= 1:
        return {"valid": True, "broken_count": 0, "links": []}

    broken_count = 0
    links = []

    for i in range(len(certs) - 1):
        child = certs[i]
        parent = certs[i + 1]
        is_direct = (child.issuer == parent.subject)
        sig_ok = False
        try:
            child.verify_directly_issued_by(parent)
            sig_ok = True
        except Exception:
            broken_count += 1

        links.append({
            "child_serial": format(child.serial_number, "x").lstrip("0") or "0",
            "parent_serial": format(parent.serial_number, "x").lstrip("0") or "0",
            "valid": sig_ok,
            "issuer_match": is_direct
        })

    return {
        "valid": broken_count == 0,
        "broken_count": broken_count,
        "links": links
    }

def identify_root_advanced(certs: List[x509.Certificate]) -> Dict[str, Any]:
    """Advanced Attestation Root identification based on SPKI SHA-256 fingerprint, subject, and issuer naming."""
    if not certs:
        return {
            "kind": "unknown",
            "name": "No Certificates Found",
            "spki_sha256": None,
            "included": False,
            "is_google_root": False,
            "note": "Chain is empty."
        }

    self_signed = [c for c in certs if c.subject == c.issuer]
    root_cert = None
    root_spki_sha256 = None
    included = False

    if self_signed:
        included = True
        root_cert = self_signed[0]
        _, root_spki_sha256 = get_spki_der_and_sha256(root_cert.public_key())
        for c in self_signed:
            _, h = get_spki_der_and_sha256(c.public_key())
            if h in ROOTS_BY_SPKI_SHA256:
                root_cert = c
                root_spki_sha256 = h
                break
    else:
        top_cert = certs[-1]
        try:
            top_issuer_str = top_cert.issuer.rfc4514_string().lower()
        except Exception:
            top_issuer_str = str(top_cert.issuer).lower()

        if not RE_SOFTWARE_ROOT.search(top_issuer_str):
            for needle, spki_h in ROOT_BY_NAME_FALLBACK.items():
                if needle in top_issuer_str:
                    root_spki_sha256 = spki_h
                    break

    # 1. Match known Google Roots
    if root_spki_sha256 and root_spki_sha256 in ROOTS_BY_SPKI_SHA256:
        root_info = ROOTS_BY_SPKI_SHA256[root_spki_sha256]
        return {
            "kind": root_info["kind"],
            "name": root_info["name"],
            "spki_sha256": root_spki_sha256,
            "included": included,
            "is_google_root": True,
            "note": root_info["note"]
        }

    # 2. Check for AOSP software root
    root_subject = ""
    if root_cert:
        try: root_subject = root_cert.subject.rfc4514_string()
        except Exception: root_subject = str(root_cert.subject)
    else:
        try: root_subject = certs[-1].issuer.rfc4514_string()
        except Exception: root_subject = str(certs[-1].issuer)

    if RE_SOFTWARE_ROOT.search(root_subject):
        return {
            "kind": "software",
            "name": "AOSP Software Attestation Root",
            "spki_sha256": root_spki_sha256,
            "included": included,
            "is_google_root": False,
            "note": "AOSP software attestation key shipped publicly. Not a hardware keybox and cannot reach STRONG integrity."
        }

    # 3. Check for Samsung Knox TEE root
    if root_cert:
        try:
            _, h = get_spki_der_and_sha256(root_cert.public_key())
            knox_pub = load_pem_public_key(KNOX_ROOT_PEM.encode("utf-8"))
            _, knox_h = get_spki_der_and_sha256(knox_pub)
            if h == knox_h:
                return {
                    "kind": "knox",
                    "name": "Samsung Knox Attestation Root",
                    "spki_sha256": h,
                    "included": included,
                    "is_google_root": False,
                    "note": "Samsung Knox Hardware TEE root certificate (OEM Root Authority). Play Integrity will not trust it."
                }
        except Exception:
            pass

    return {
        "kind": "unknown",
        "name": root_subject or "Custom / Non-Google Attestation Root",
        "spki_sha256": root_spki_sha256,
        "included": included,
        "is_google_root": False,
        "note": "Root Authority is not Google and the chain does not end at a Google attestation root. Play Integrity will not trust it."
    }

def check_revocation_status_advanced(certs: List[x509.Certificate]) -> Dict[str, Any]:
    """Checks serial numbers across the certificate chain against Google CRL."""
    if not os.path.exists(STATUS_FILE_PATH):
        return {"revoked": False, "reason": None, "revoked_serials": []}

    try:
        with open(STATUS_FILE_PATH, "r") as f:
            status_data = json.load(f)

        entries = status_data.get("entries", {})
        revoked_serials = []
        revoke_reason = None

        for cert in certs:
            sn_int = cert.serial_number
            sn_hex = format(sn_int, "x").lower()
            sn_hex_clean = sn_hex.lstrip("0") or "0"
            sn_dec = str(sn_int)

            matched_entry = entries.get(sn_hex_clean) or entries.get(sn_hex) or entries.get(sn_dec)
            if matched_entry:
                reason = matched_entry.get("reason", "REVOKED in Google CRL")
                revoked_serials.append({"serial": sn_hex_clean, "reason": reason})
                if not revoke_reason:
                    revoke_reason = reason

        if revoked_serials:
            return {
                "revoked": True,
                "reason": revoke_reason or "Revoked in Google CRL",
                "revoked_serials": revoked_serials
            }
    except Exception as e:
        logger.error(f"Error checking attestation status: {e}")
        return {"revoked": False, "reason": f"Check error: {str(e)}", "revoked_serials": []}

    return {"revoked": False, "reason": None, "revoked_serials": []}

def check_softban_status_advanced(certs: List[x509.Certificate], root_info: Dict[str, Any]) -> Dict[str, Any]:
    """Checks if a keybox is softbanned via AOSP software root or Specter Catalog."""
    if root_info.get("kind") == "software":
        return {
            "is_softbanned": True,
            "reason": "AOSP Software Attestation Root - Play Integrity evaluates as Device Integrity only",
            "specter_match": False
        }

    file_serials = set()
    if os.path.exists(SOFTBAN_FILE_PATH):
        try:
            with open(SOFTBAN_FILE_PATH, "r") as f:
                sb_data = json.load(f)
                if isinstance(sb_data, list):
                    file_serials.update(str(s).lower() for s in sb_data)
                elif isinstance(sb_data, dict):
                    file_serials.update(str(s).lower() for s in sb_data.get("serials", []))
                    file_serials.update(str(s).lower() for s in sb_data.get("entries", {}).keys())
        except Exception as e:
            logger.warning(f"Could not read softban file: {e}")

    combined_softbanned = KNOWN_SOFTBANNED_SERIALS.union(file_serials)

    for cert in certs:
        sn_int = cert.serial_number
        sn_hex = format(sn_int, "x").lower()
        sn_hex_clean = sn_hex.lstrip("0") or "0"
        sn_dec = str(sn_int)

        if (sn_hex in combined_softbanned) or (sn_hex_clean in combined_softbanned) or (sn_dec in combined_softbanned):
            return {
                "is_softbanned": True,
                "reason": f"Flagged in Specter Softban Catalog (Serial: {sn_hex_clean}) - cannot pass Strong hardware attestation",
                "specter_match": True
            }

    return {
        "is_softbanned": False,
        "reason": None,
        "specter_match": False
    }

def validate_keybox_xml(xml_content: str) -> Dict[str, Any]:
    """Comprehensive keybox validator enforcing Google Root Trust, Chain Signatures, Key Match, Expiry, CRL, and Softban."""
    parsed = parse_keybox_xml(xml_content)
    device_id = parsed["device_id"]
    algorithm = parsed["algorithm"]
    private_key_pem = parsed["private_key_pem"]
    cert_pems = parsed["cert_pems"]

    if not cert_pems:
        raise ValueError("No certificates found in Keybox.")

    certs = [load_cert_robust(pem) for pem in cert_pems]
    leaf_cert = certs[0]
    serial_number_hex = format(leaf_cert.serial_number, "x").lstrip("0") or "0"

    try:
        subject_str = leaf_cert.subject.rfc4514_string()
    except Exception:
        subject_str = str(leaf_cert.subject)

    # 1. Private Key Match
    private_key_match = None
    if private_key_pem:
        try:
            priv_key = load_private_key_robust(private_key_pem, leaf_cert.public_key())
            _, priv_pub_h = get_spki_der_and_sha256(priv_key.public_key())
            _, cert_pub_h = get_spki_der_and_sha256(leaf_cert.public_key())
            private_key_match = (priv_pub_h == cert_pub_h)
        except Exception as e:
            logger.error(f"Private key match verification exception: {e}")
            private_key_match = False

    # 2. Chain Signatures
    chain_report = verify_certificate_chain_advanced(certs)
    chain_valid = chain_report["valid"]

    # 3. Root Attestation Identification
    root_info = identify_root_advanced(certs)
    root_type = root_info["kind"]
    root_name = root_info["name"]
    is_google_root = root_info.get("is_google_root", False)

    # 4. Validity Window & Expiration
    validity_list = [check_cert_validity(c) for c in certs]
    all_valid = all(v["valid"] for v in validity_list)
    any_expired = any(v["expired"] for v in validity_list)

    earliest_not_after = min(v["not_after"] for v in validity_list)
    now_utc_dt = datetime.datetime.now(datetime.timezone.utc)
    days_left = (earliest_not_after - now_utc_dt).total_seconds() / 86400.0
    is_expired = any_expired or (days_left <= 0)
    is_expiring_soon = (0 < days_left <= 14) and not is_expired

    # 5. CRL Verification
    rev_info = check_revocation_status_advanced(certs)
    revoked = rev_info["revoked"]
    revoke_reason = rev_info["reason"]

    # 6. Softban Check
    softban_info = check_softban_status_advanced(certs, root_info)
    is_softbanned = softban_info["is_softbanned"]
    softban_reason = softban_info["reason"]

    # 7. Classification Status: "STRONG" | "SOFTBAN" | "REVOKED" | "EXPIRED" | "INVALID"
    if revoked:
        status = "REVOKED"
        integrity_verdict = "Revoked in Google CRL"
    elif is_expired:
        status = "EXPIRED"
        integrity_verdict = "Expired Certificate Chain"
    elif (not chain_valid) or (private_key_match is False):
        status = "INVALID"
        if not chain_valid:
            integrity_verdict = "Broken Certificate Chain Signature"
        elif private_key_match is False:
            integrity_verdict = "Private Key Mismatched from Leaf Certificate"
        else:
            integrity_verdict = "Invalid Certificate Structure"
    elif not is_google_root and root_type != "software":
        status = "INVALID"
        if root_type == "knox":
            integrity_verdict = "Untrusted Root Authority: Samsung Knox Root (Chain does not end at a Google attestation root; Play Integrity will not trust it)"
        else:
            display_root = root_name if root_name and root_name != "Unknown" else "Non-Google Root"
            integrity_verdict = f"Untrusted Root Authority: {display_root} (Chain does not end at a Google attestation root; Play Integrity will not trust it)"
    elif root_type == "software" or is_softbanned:
        status = "SOFTBAN"
        if is_softbanned:
            integrity_verdict = softban_reason or "Device Integrity (Softbanned in Specter Catalog)"
        else:
            integrity_verdict = "Device Integrity (AOSP Software Root - Play Integrity evaluates as basic device integrity only)"
    elif root_type in ["hardware", "rkp"] and is_google_root:
        status = "STRONG"
        if root_type == "hardware":
            integrity_verdict = "Strong Hardware Attestation (Google Hardware Root CA · Trusted by Play Integrity)"
        elif root_type == "rkp":
            integrity_verdict = "Strong Hardware Attestation (Google Key Attestation CA1 RKP · Trusted by Play Integrity)"
        else:
            integrity_verdict = "Strong Hardware Attestation (Google Attestation Root · Trusted by Play Integrity)"
    else:
        status = "INVALID"
        integrity_verdict = "Untrusted Root Authority (Chain does not end at a Google attestation root; Play Integrity will not trust it)"

    check_time = now_utc_dt.strftime("%Y-%m-%d %H:%M:%S")

    cert_infos = []
    for idx, (cert, v_info) in enumerate(zip(certs, validity_list)):
        try:
            c_sub = cert.subject.rfc4514_string()
            c_iss = cert.issuer.rfc4514_string()
        except Exception:
            c_sub = str(cert.subject)
            c_iss = str(cert.issuer)

        cert_infos.append({
            "level": idx,
            "serialNumber": format(cert.serial_number, "x").lstrip("0") or "0",
            "subject": c_sub,
            "issuer": c_iss,
            "notBefore": v_info["not_before"].strftime("%Y-%m-%d %H:%M:%S"),
            "notAfter": v_info["not_after"].strftime("%Y-%m-%d %H:%M:%S"),
            "isValid": v_info["valid"],
            "isExpired": v_info["expired"]
        })

    return {
        "deviceId": device_id,
        "algorithm": algorithm,
        "serialNumber": serial_number_hex,
        "subject": subject_str,
        "certValid": all_valid and not is_expired,
        "certExpired": is_expired,
        "isExpired": is_expired,
        "privateKeyMatch": private_key_match,
        "chainValid": chain_valid,
        "brokenLinksCount": chain_report["broken_count"],
        "rootType": root_type,
        "rootName": root_name,
        "rootInfo": root_info,
        "isGoogleRoot": is_google_root,
        "expiresAt": earliest_not_after.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "daysLeft": 0 if is_expired else max(0, int(days_left)),
        "isExpiringSoon": is_expiring_soon,
        "certCount": len(certs),
        "revoked": revoked,
        "revokeReason": revoke_reason,
        "isSoftbanned": is_softbanned,
        "softbanReason": softban_reason,
        "status": status,
        "integrityVerdict": integrity_verdict,
        "checkTime": check_time,
        "certInfos": cert_infos
    }

# ==========================================
# 5. BASE64 STORAGE & DATABASE HELPERS
# ==========================================
def ensure_base64_xml(content: str) -> str:
    """Ensures XML content is stored as clean Base64 string in database."""
    if not content or not str(content).strip():
        return ""
    raw = str(content).strip()
    if not raw.startswith("<"):
        try:
            stripped = RE_WHITESPACE.sub("", raw)
            pad = len(stripped) % 4
            padded = stripped + ("=" * ((4 - pad) % 4))
            dec = base64.b64decode(padded).decode("utf-8", errors="ignore")
            if any(k in dec for k in ["<AndroidAttestation", "<Keybox", "<CertificateChain", "<?xml"]):
                return stripped
        except Exception:
            pass
    return base64.b64encode(raw.encode("utf-8")).decode("utf-8")

def decode_base64_xml(content: str) -> str:
    """Decodes Base64 XML string back into standard plaintext XML for client response."""
    if not content or not str(content).strip():
        return ""
    raw = str(content).strip()
    if raw.startswith("<"):
        return raw
    try:
        stripped = RE_WHITESPACE.sub("", raw)
        pad = len(stripped) % 4
        padded = stripped + ("=" * ((4 - pad) % 4))
        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
        if any(k in decoded for k in ["<AndroidAttestation", "<Keybox", "<CertificateChain", "<?xml"]):
            return decoded
    except Exception:
        pass
    return raw

def build_keybox_record(
    res: Dict[str, Any],
    xml_content: str,
    now_str: str,
    source: str = "Web Verification",
    source_url: Optional[str] = None,
    existing: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Constructs uniform MongoDB update payload for a validated keybox."""
    status_str = res.get("status", "INVALID")
    serial = res.get("serialNumber") or "unknown"
    is_revoked_or_invalid = status_str in ["REVOKED", "EXPIRED", "INVALID"]

    detected_revoked_at = None
    if is_revoked_or_invalid:
        detected_revoked_at = (existing.get("detected_revoked_at") if existing else None) or now_str

    created_at = (existing.get("created_at") if existing else None) or now_str
    device_id = (existing.get("device_id") if (existing and existing.get("device_id")) else None) or res.get("deviceId", "Unknown")

    doc = {
        "device_id": device_id,
        "serial_number": serial,
        "algorithm": res.get("algorithm", "RSA/ECDSA"),
        "root_type": res.get("rootType", "Attestation Root"),
        "root_name": res.get("rootName", "Attestation Root"),
        "is_google_root": res.get("isGoogleRoot", False),
        "days_left": res.get("daysLeft", 0),
        "expires_at": res.get("expiresAt", ""),
        "is_expiring_soon": res.get("isExpiringSoon", False),
        "chain_valid": res.get("chainValid", True),
        "private_key_match": res.get("privateKeyMatch", True),
        "is_softbanned": res.get("isSoftbanned", False),
        "xml_content": ensure_base64_xml(xml_content),
        "created_at": created_at,
        "last_checked_at": now_str,
        "status": status_str,
        "detected_revoked_at": detected_revoked_at,
        "source": (existing.get("source") if (existing and existing.get("source")) else None) or source
    }
    if source_url:
        doc["source_url"] = source_url
    elif existing and existing.get("source_url"):
        doc["source_url"] = existing.get("source_url")
    return doc

def migrate_existing_keyboxes_to_base64():
    """Converts any legacy plaintext XML in database to Base64 encoding."""
    try:
        kbs = list(db.keyboxes.find())
        migrated = 0
        for kb in kbs:
            xml_raw = kb.get("xml_content")
            if xml_raw and str(xml_raw).strip().startswith("<"):
                b64_val = ensure_base64_xml(xml_raw)
                db.keyboxes.update_one({"_id": kb["_id"]}, {"$set": {"xml_content": b64_val}})
                migrated += 1
        if migrated > 0:
            logger.info(f"Database Migration: Converted {migrated} keybox(es) to Base64 storage.")
    except Exception as e:
        logger.error(f"Error during Base64 keybox database migration: {e}")

def purge_expired_revoked_keyboxes() -> int:
    """Deletes all REVOKED or INVALID keyboxes after 24 hours of detection."""
    try:
        cutoff = datetime.datetime.now(DHAKA_TZ) - datetime.timedelta(hours=24)
        cutoff_str = cutoff.isoformat()

        query = {
            "status": {"$in": ["REVOKED", "EXPIRED", "INVALID"]},
            "$or": [
                {"detected_revoked_at": {"$lte": cutoff_str}},
                {"detected_revoked_at": None, "created_at": {"$lte": cutoff_str}}
            ]
        }
        res = db.keyboxes.delete_many(query)
        if res.deleted_count > 0:
            logger.info(f"Auto-purged {res.deleted_count} expired REVOKED/INVALID keyboxes (>24h since detection).")
        return res.deleted_count
    except Exception as e:
        logger.error(f"Error in purge_expired_revoked_keyboxes: {e}")
        return 0

def recheck_all_keyboxes() -> dict:
    """Re-validates all stored keyboxes against latest CRL / Softban catalogs and purges expired ones."""
    purge_expired_revoked_keyboxes()
    stored_keyboxes = list(db.keyboxes.find())
    now_str = get_now_iso()

    counts = {"checked": 0, "strong": 0, "softban": 0, "revoked": 0, "invalid": 0}

    if stored_keyboxes:
        logger.info(f"Re-verifying {len(stored_keyboxes)} stored keyboxes...")
        for kb in stored_keyboxes:
            xml_content = kb.get("xml_content")
            serial_number = kb.get("serial_number")
            if not xml_content or not serial_number:
                continue

            try:
                res = validate_keybox_xml(xml_content)
                status_str = res.get("status", "INVALID")
                if status_str == "STRONG": counts["strong"] += 1
                elif status_str == "SOFTBAN": counts["softban"] += 1
                elif status_str == "REVOKED": counts["revoked"] += 1
                elif status_str == "EXPIRED": counts["invalid"] += 1
                else: counts["invalid"] += 1

                doc = build_keybox_record(res, xml_content, now_str, kb.get("source", "Stored"), kb.get("source_url"), kb)
                db.keyboxes.update_one({"serial_number": serial_number}, {"$set": doc})
                counts["checked"] += 1
            except Exception as ve:
                logger.error(f"Keybox re-checker failed for serial {serial_number}: {ve}")

    purge_expired_revoked_keyboxes()

    db.scraper_config.update_one(
        {"type": "pool_meta"},
        {"$set": {
            "type": "pool_meta",
            "last_checked_at": now_str,
            "checked_count": counts["checked"],
            "strong_count": counts["strong"],
            "softban_count": counts["softban"],
            "revoked_count": counts["revoked"],
            "invalid_count": counts["invalid"]
        }},
        upsert=True
    )

    return {
        "success": True,
        "last_checked_at": now_str,
        "checked_count": counts["checked"],
        "strong_count": counts["strong"],
        "softban_count": counts["softban"],
        "revoked_count": counts["revoked"],
        "invalid_count": counts["invalid"]
    }

def reclassify_all_stored_keyboxes():
    """Immediately re-verifies and reclassifies all stored keyboxes."""
    recheck_all_keyboxes()

# ==========================================
# 6. RAW URL SOURCES SCRAPER ENGINE
# ==========================================
def normalize_source_url(url_input: str) -> str:
    """Normalizes raw source URLs (GitHub blob -> raw, Pastebin -> raw)."""
    url = str(url_input).strip()
    if not url:
        return ""
    github_match = RE_GITHUB_BLOB.match(url)
    if github_match:
        user, repo, rest = github_match.groups()
        return f"https://raw.githubusercontent.com/{user}/{repo}/{rest}"
    pastebin_match = RE_PASTEBIN.match(url)
    if pastebin_match:
        code = pastebin_match.group(1)
        return f"https://pastebin.com/raw/{code}"
    return url

def extract_keyboxes_from_raw_content(content: str) -> List[str]:
    """Extracts AndroidAttestation / Keybox XML strings from raw web page / file content."""
    if not content or not str(content).strip():
        return []

    raw_str = str(content).strip()
    text_candidates = [raw_str]

    # Check for direct Base64 encoding
    stripped = RE_WHITESPACE.sub("", raw_str)
    try:
        pad = len(stripped) % 4
        decoded_b64 = base64.b64decode(stripped + ("=" * ((4 - pad) % 4))).decode("utf-8", errors="ignore")
        if any(k in decoded_b64 for k in ["<AndroidAttestation", "<Keybox", "<CertificateChain", "<?xml"]):
            text_candidates.append(decoded_b64)
    except Exception:
        pass

    # Check for embedded Base64 chunks
    for m in RE_B64_BLOCK.finditer(raw_str):
        try:
            dec_chunk = base64.b64decode(m.group(0)).decode("utf-8", errors="ignore")
            if any(k in dec_chunk for k in ["<AndroidAttestation", "<Keybox", "<CertificateChain"]):
                text_candidates.append(dec_chunk)
        except Exception:
            pass

    extracted = []
    seen_hashes = set()

    for txt in text_candidates:
        if not txt or not txt.strip():
            continue

        clean_txt = RE_XML_HEADER.sub("", txt).strip()
        parsed_via_et = False

        try:
            root = ET.fromstring(clean_txt)
            keyboxes = [e for e in root.iter() if e.tag.endswith("Keybox")]
            if keyboxes:
                parsed_via_et = True
                for kb in keyboxes:
                    kb_xml = ET.tostring(kb, encoding="unicode").strip()
                    kb_hash = RE_WHITESPACE.sub("", kb_xml)
                    if kb_hash not in seen_hashes:
                        seen_hashes.add(kb_hash)
                        wrapped = f'<?xml version="1.0"?>\n<AndroidAttestation>\n    <NumberOfKeyboxes>1</NumberOfKeyboxes>\n    {kb_xml}\n</AndroidAttestation>'
                        extracted.append(wrapped)
        except Exception:
            pass

        if not parsed_via_et:
            for match in RE_ATTESTATION_XML.finditer(txt):
                xml_block = match.group(0).strip()
                block_hash = RE_WHITESPACE.sub("", xml_block)
                if block_hash not in seen_hashes:
                    seen_hashes.add(block_hash)
                    extracted.append(xml_block)

            for match in RE_KEYBOX_XML.finditer(txt):
                xml_block = match.group(0).strip()
                block_hash = RE_WHITESPACE.sub("", xml_block)
                if block_hash not in seen_hashes:
                    seen_hashes.add(block_hash)
                    wrapped = f'<?xml version="1.0"?>\n<AndroidAttestation>\n    <NumberOfKeyboxes>1</NumberOfKeyboxes>\n    {xml_block}\n</AndroidAttestation>'
                    extracted.append(wrapped)

            if not extracted and ("<AndroidAttestation" in txt or "<Keybox" in txt or "<CertificateChain" in txt):
                txt_hash = RE_WHITESPACE.sub("", txt.strip())
                if txt_hash not in seen_hashes:
                    seen_hashes.add(txt_hash)
                    extracted.append(txt.strip())

    return extracted

def parse_source_config(
    src_item: Any,
    default_interval: float = 1.0
) -> Tuple[str, str, str, float, Optional[str], Optional[str]]:
    """Parses source item into (display_name, raw_url, source_type, interval_hours, last_scraped_at, scan_status)."""
    name, url, source_type = "", "", "raw_url"
    interval = default_interval
    last_scraped_at, scan_status = None, "Ready"

    if isinstance(src_item, dict):
        url = str(src_item.get("url") or src_item.get("link") or "").strip()
        name = str(src_item.get("name") or src_item.get("title") or "").strip()
        source_type = str(src_item.get("type") or "raw_url").strip()
        if src_item.get("interval") is not None:
            try: interval = float(src_item["interval"])
            except (ValueError, TypeError): pass
        last_scraped_at = src_item.get("last_scraped_at")
        scan_status = src_item.get("scan_status") or "Ready"
    else:
        url = str(src_item).strip()

    url = normalize_source_url(url)
    if "specter" in url.lower() or "catalog" in url.lower() or "dpejoh" in url.lower():
        source_type = "specter"

    if not name and url:
        try:
            parsed = urlparse(url)
            name = parsed.path.rstrip("/").split("/")[-1] or parsed.netloc
        except Exception:
            name = url[:30]

    return name or url, url, source_type, interval, last_scraped_at, scan_status

async def fetch_with_retry(
    http_client: httpx.AsyncClient,
    target_url: str,
    max_retries: int = 5,
) -> Optional[httpx.Response]:
    """Fetches a URL, retrying with Retry-After or exponential backoff on 429/5xx/network errors."""
    last_resp: Optional[httpx.Response] = None
    for attempt in range(max_retries + 1):
        try:
            resp = await http_client.get(target_url)
            last_resp = resp
            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                if attempt < max_retries:
                    retry_after = resp.headers.get("Retry-After")
                    wait_s = min(1.0 * (2 ** attempt), 15.0)
                    if retry_after:
                        try:
                            wait_s = min(max(float(retry_after), 0.5), 30.0)
                        except ValueError:
                            pass
                    logger.warning(
                        f"HTTP {resp.status_code} on {target_url}; retrying in {wait_s:.1f}s ({attempt + 1}/{max_retries})..."
                    )
                    await asyncio.sleep(wait_s)
                    continue
            return resp
        except httpx.RequestError as req_e:
            if attempt < max_retries:
                wait_s = min(1.0 * (2 ** attempt), 15.0)
                logger.warning(
                    f"Network error on {target_url} ({req_e}); retrying in {wait_s:.1f}s ({attempt + 1}/{max_retries})..."
                )
                await asyncio.sleep(wait_s)
                continue
            logger.warning(f"Failed fetching {target_url} after {max_retries + 1} attempts: {req_e}")
            return None
    return last_resp

async def run_sources_keybox_scraper(
    sources_list: List[Any],
    default_interval: float = 1.0
) -> Dict[str, Any]:
    """Fetches raw URLs, extracts Keybox XML payloads, and verifies against database."""
    cleaned_sources: List[Tuple[str, str, str, float]] = []
    for src in sources_list:
        name, url, stype, inv, _, _ = parse_source_config(src, default_interval=default_interval)
        if url and not any(s[1] == url for s in cleaned_sources):
            cleaned_sources.append((name, url, stype, inv))

    if not cleaned_sources:
        raise ValueError("No valid Raw Source URLs provided.")

    by_source = {
        name: {
            "url": url,
            "type": stype,
            "scraped_files": 0,
            "valid_found": 0,
            "saved_to_db": 0,
            "duplicates_found": 0,
            "revoked_or_invalid": 0,
            "skipped_existing": 0,
            "status": "completed",
            "error": None
        }
        for name, url, stype, _ in cleaned_sources
    }

    stats = {
        "scraped_files": 0,
        "valid_found": 0,
        "saved_to_db": 0,
        "duplicates_found": 0,
        "revoked_or_invalid": 0,
        "skipped_existing": 0,
        "details": [],
        "by_source": by_source
    }

    now_str = get_now_iso()
    logger.info(f"Starting Raw URL Sources scraper for {len(cleaned_sources)} source(s)...")

    async with httpx.AsyncClient(
        timeout=30.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0.0.0 Safari/537.36"}
    ) as http_client:
        for name, url, stype, _ in cleaned_sources:
            logger.info(f"Fetching raw URL source: {name} ({url})...")
            stats["details"].append({"type": "info", "text": f"Fetching source '{name}' from {url}..."})
            try:
                resp = await http_client.get(url)
                if resp.status_code >= 400:
                    raise ValueError(f"HTTP {resp.status_code}: {resp.reason_phrase}")

                raw_text = resp.text
                if not raw_text or not raw_text.strip():
                    stats["details"].append({"type": "info", "text": f"{name}: Empty response received."})
                    continue

                extracted_xmls = extract_keyboxes_from_raw_content(raw_text)

                # Check JSON API catalog response
                if not extracted_xmls:
                    try:
                        parsed_json = json.loads(raw_text)
                        items = []
                        if isinstance(parsed_json, list):
                            items = parsed_json
                        elif isinstance(parsed_json, dict):
                            for k in ["keys", "data", "items", "results", "keyboxes", "list"]:
                                if isinstance(parsed_json.get(k), list):
                                    items = parsed_json[k]
                                    break

                        if items:
                            parsed_url = urlparse(url)
                            origin = f"{parsed_url.scheme}://{parsed_url.netloc}"
                            stats["details"].append({
                                "type": "info",
                                "text": f"{name}: Detected JSON catalog with {len(items)} key item(s)."
                            })
                            downloaded_items = 0
                            failed_items = 0
                            for idx, item in enumerate(items):
                                if idx > 0:
                                    await asyncio.sleep(0.1)
                                if isinstance(item, dict):
                                    inline_xml = item.get("xml") or item.get("xml_content") or item.get("content") or item.get("keybox")
                                    if inline_xml:
                                        found = extract_keyboxes_from_raw_content(str(inline_xml))
                                        if found:
                                            extracted_xmls.extend(found)
                                            downloaded_items += 1
                                            continue

                                    fetched_xml = False
                                    kid = item.get("id")
                                    dl_path = item.get("download_url") or item.get("url") or item.get("link")
                                    if dl_path and isinstance(dl_path, str) and dl_path.startswith(("http://", "https://", "/")):
                                        if dl_path.startswith("/"):
                                            dl_path = f"{origin}{dl_path}"
                                        if dl_path != url:
                                            sub_r = await fetch_with_retry(http_client, dl_path)
                                            if sub_r is not None and sub_r.status_code == 200:
                                                found = extract_keyboxes_from_raw_content(sub_r.text)
                                                if found:
                                                    extracted_xmls.extend(found)
                                                    fetched_xml = True

                                    if not fetched_xml and kid is not None:
                                        api_dl_url = f"{origin}/api/download?id={kid}"
                                        sub_r = await fetch_with_retry(http_client, api_dl_url)
                                        if sub_r is not None and sub_r.status_code == 200:
                                            found = extract_keyboxes_from_raw_content(sub_r.text)
                                            if found:
                                                extracted_xmls.extend(found)
                                                fetched_xml = True

                                    if fetched_xml:
                                        downloaded_items += 1
                                    else:
                                        failed_items += 1
                                        label = f"ID {kid}" if kid is not None else (dl_path or f"item #{idx + 1}")
                                        logger.warning(f"{name}: Failed to download keybox XML for {label} after retries.")
                                        stats["details"].append({
                                            "type": "warning",
                                            "text": f"{name}: Failed to download keybox for {label} after retries."
                                        })

                            summary = f"{name}: Downloaded XML from {downloaded_items}/{len(items)} catalog item(s)."
                            if failed_items:
                                summary += f" ({failed_items} failed)"
                            logger.info(summary)
                            stats["details"].append({"type": "info", "text": summary})
                    except json.JSONDecodeError:
                        pass

                # Check URL lists (one per line)
                if not extracted_xmls:
                    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip().startswith("http")]
                    if lines:
                        stats["details"].append({"type": "info", "text": f"{name}: Found {len(lines)} nested URLs."})
                        downloaded_lines = 0
                        for idx, sub_url in enumerate(lines):
                            if idx > 0:
                                await asyncio.sleep(0.1)
                            sub_resp = await fetch_with_retry(http_client, normalize_source_url(sub_url))
                            if sub_resp is not None and sub_resp.status_code == 200:
                                found = extract_keyboxes_from_raw_content(sub_resp.text)
                                if found:
                                    extracted_xmls.extend(found)
                                    downloaded_lines += 1
                        logger.info(f"{name}: Downloaded XML from {downloaded_lines}/{len(lines)} nested URL(s).")
                        stats["details"].append({
                            "type": "info",
                            "text": f"{name}: Downloaded XML from {downloaded_lines}/{len(lines)} nested URL(s)."
                        })

                if not extracted_xmls:
                    stats["details"].append({"type": "info", "text": f"{name}: No valid Keybox XML structures found."})
                    continue

                for i, xml_str in enumerate(extracted_xmls, 1):
                    stats["scraped_files"] += 1
                    if name in by_source: by_source[name]["scraped_files"] += 1

                    try:
                        res = validate_keybox_xml(xml_str)
                        status_str = res.get("status", "INVALID")
                        serial = res.get("serialNumber") or f"url_{abs(hash(url))}_{i}"
                        is_revoked = res.get("revoked", False) or status_str == "REVOKED"
                        is_valid = status_str in ["STRONG", "SOFTBAN"] and not is_revoked
                        item_label = f"Keybox #{i}" if len(extracted_xmls) > 1 else "Keybox"

                        # Do not pull revoked, invalid, or expired keyboxes from sources
                        if not is_valid:
                            stats["revoked_or_invalid"] += 1
                            if name in by_source: by_source[name]["revoked_or_invalid"] += 1
                            if is_revoked:
                                revoke_reason = res.get("revokeReason") or "Google CRL Revoked"
                                reason_text = f"REVOKED [{revoke_reason}]"
                                item_type = "revoked"
                            elif res.get("certExpired") or not res.get("certValid"):
                                reason_text = "INVALID [Cert Expired/Invalid]"
                                item_type = "invalid"
                            elif not res.get("chainValid"):
                                reason_text = "INVALID [Chain Invalid]"
                                item_type = "invalid"
                            elif res.get("privateKeyMatch") is False:
                                reason_text = "INVALID [Private Key Mismatch]"
                                item_type = "invalid"
                            else:
                                reason_text = f"INVALID [{res.get('integrityVerdict', 'Invalid')}]"
                                item_type = "invalid"

                            stats["details"].append({
                                "type": item_type,
                                "text": f"{name} ({item_label}): SN {serial} -> {reason_text} (Skipped - Not saved to pool)"
                            })
                            continue

                        existing = db.keyboxes.find_one({"serial_number": serial})
                        doc = build_keybox_record(res, xml_str, now_str, name, url, existing)
                        db.keyboxes.update_one({"serial_number": serial}, {"$set": doc}, upsert=True)

                        stats["valid_found"] += 1
                        if name in by_source: by_source[name]["valid_found"] += 1

                        reason = ""
                        if res.get("isSoftbanned"): reason = f" [{res.get('softbanReason', 'Softbanned')}]"

                        if existing:
                            stats["skipped_existing"] += 1
                            stats["duplicates_found"] += 1
                            if name in by_source:
                                by_source[name]["skipped_existing"] += 1
                                by_source[name]["duplicates_found"] += 1
                            first_added = existing.get("created_at") or "earlier"
                            stats["details"].append({
                                "type": "warning",
                                "text": f"{name} ({item_label}): Duplicate Keybox (SN {serial}) - Already present (added {first_added}). Status: {status_str}{reason}"
                            })
                        else:
                            stats["saved_to_db"] += 1
                            if name in by_source: by_source[name]["saved_to_db"] += 1
                            stats["details"].append({
                                "type": status_str.lower() if status_str in ["STRONG", "SOFTBAN"] else "invalid",
                                "text": f"{name} ({item_label}): SN {serial} -> {status_str}{reason} (Saved to DB Pool)"
                            })
                    except Exception as ve:
                        stats["revoked_or_invalid"] += 1
                        if name in by_source: by_source[name]["revoked_or_invalid"] += 1
                        stats["details"].append({"type": "error", "text": f"{name}: XML parse error ({str(ve)})"})

            except Exception as e:
                logger.error(f"Error scraping source {name} ({url}): {e}")
                if name in by_source:
                    by_source[name]["status"] = "error"
                    by_source[name]["error"] = str(e)
                stats["details"].append({"type": "error", "text": f"Error fetching {name} ({url}): {e}"})

    return stats

# ==========================================
# 7. BACKGROUND TASKS
# ==========================================
async def update_attestation_status_loop():
    """Refreshes Google's attestation status list every 3 hours."""
    logger.info("Background Google attestation status downloader loop started.")
    if not os.path.exists(DATA_DIR):
        os.makedirs(DATA_DIR)

    url = "https://android.googleapis.com/attestation/status"
    while True:
        try:
            logger.info("Downloading latest attestation status list from Google...")
            async with httpx.AsyncClient(timeout=30.0) as http_client:
                response = await http_client.get(f"{url}?ts={int(time.time())}", headers={
                    "Cache-Control": "max-age=0, no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache"
                })
                if response.status_code == 200:
                    status_json = response.json()
                    with open(STATUS_FILE_PATH, "w") as f:
                        json.dump(status_json, f)
                    logger.info(f"Updated attestation status list ({len(status_json.get('entries', {}))} entries).")
        except Exception as e:
            logger.error(f"Error in attestation status downloader loop: {e}")

        await asyncio.sleep(10800)

async def verify_stored_keyboxes_loop():
    """Periodic checker that re-validates stored keyboxes and purges expired ones."""
    logger.info("Background stored keybox verification loop started.")
    await asyncio.sleep(1)
    while True:
        try:
            recheck_all_keyboxes()
        except Exception as e:
            logger.error(f"Error in keybox re-verification loop: {e}")
        await asyncio.sleep(3600)

async def background_sources_scraper_loop():
    """Background task monitoring raw URL sources and scraping when due."""
    logger.info("Background Raw URL Sources Scraper loop started.")
    await asyncio.sleep(20)

    while True:
        try:
            config_doc = db.scraper_config.find_one({"type": "sources_scraper"}) or {}
            saved_sources = config_doc.get("sources") or []
            now_dt = datetime.datetime.now(DHAKA_TZ)
            due_sources = []

            for sc in saved_sources:
                name, url, stype, inv, last_scraped, _ = parse_source_config(sc)
                if not url: continue
                is_due = True
                if last_scraped:
                    try:
                        last_dt = datetime.datetime.fromisoformat(last_scraped)
                        if (now_dt - last_dt).total_seconds() / 3600.0 < inv:
                            is_due = False
                    except Exception:
                        is_due = True
                if is_due:
                    due_sources.append({"name": name, "url": url, "type": stype, "interval": inv})

            if due_sources:
                logger.info(f"Running automated background Raw URL Sources Scraper for {len(due_sources)} source(s)...")
                results = await run_sources_keybox_scraper(due_sources)
                now_str = now_dt.isoformat()
                by_source = results.get("by_source", {})
                updated_sources = []
                for sc in saved_sources:
                    name, url, stype, inv, last_scraped, scan_status = parse_source_config(sc)
                    if url and any(parse_source_config(ds)[1] == url for ds in due_sources):
                        source_res = by_source.get(name, {})
                        scraped_count = source_res.get("scraped_files", 0)
                        status_txt = f"OK (Found {scraped_count} candidate(s))" if source_res.get("status") == "completed" else (source_res.get("error") or "Scan Failed")
                        updated_sources.append({
                            "name": name,
                            "url": url,
                            "type": stype,
                            "interval": inv,
                            "last_scraped_at": now_str,
                            "scan_status": status_txt
                        })
                    else:
                        updated_sources.append(sc)

                db.scraper_config.update_one(
                    {"type": "sources_scraper"},
                    {
                        "$set": {"type": "sources_scraper", "sources": updated_sources, "last_run_at": now_str},
                        "$unset": {"last_results": ""}
                    },
                    upsert=True
                )
        except Exception as e:
            logger.error(f"Error in background Raw URL Sources Scraper loop: {e}")

        await asyncio.sleep(60)

# ==========================================
# 7B. PIF.JSON GENERATOR & BACKGROUND REFRESH
# ==========================================
PIF_DEFAULT_DEVICE = "bluejay"

PIF_FIRST_API_LEVELS = {
    "bluejay": 32,
    "panther": 33, "cheetah": 33, "lynx": 33, "felix": 33, "tangorpro": 33,
    "shiba": 34, "husky": 34, "akita": 34, "tokay": 34, "caiman": 34, "komodo": 34, "comet": 34,
    "tegu": 35, "stallion": 35,
    "frankel": 36, "blazer": 36, "mustang": 36, "rango": 36,
    "cubs": 37, "grizzly": 37, "kodiak": 37, "yogi": 37,
}

PIF_FALLBACK_DEVICES = [
    {"device": "bluejay", "model": "Pixel 6a", "product": "bluejay_beta"},
]

PIF_REFRESH_LOCK = asyncio.Lock()

def normalize_pif_device(device: Optional[str]) -> str:
    """Normalizes a Pixel device codename and defaults to bluejay."""
    cleaned = (device or "").strip().lower()
    if cleaned.endswith("_beta"):
        cleaned = cleaned[:-5]
    return cleaned or PIF_DEFAULT_DEVICE

def get_pif_first_api_level(device: str) -> str:
    """Returns FIRST_API_LEVEL string for a Pixel device codename."""
    return str(PIF_FIRST_API_LEVELS.get(device, 32))

def ensure_bluejay_in_devices(devices: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Ensures bluejay is always present and listed first in available Pixel devices."""
    seen = set()
    ordered: List[Dict[str, str]] = []
    bluejay_entry = None

    for item in devices:
        dev = normalize_pif_device(item.get("device"))
        if dev in seen:
            continue
        seen.add(dev)
        entry = {
            "device": dev,
            "model": item.get("model") or dev,
            "product": item.get("product") or f"{dev}_beta",
            "first_api_level": get_pif_first_api_level(dev),
        }
        if dev == PIF_DEFAULT_DEVICE:
            bluejay_entry = entry
        else:
            ordered.append(entry)

    if not bluejay_entry:
        bluejay_entry = {
            "device": PIF_DEFAULT_DEVICE,
            "model": "Pixel 6a",
            "product": "bluejay_beta",
            "first_api_level": get_pif_first_api_level(PIF_DEFAULT_DEVICE),
        }

    return [bluejay_entry] + ordered

def _extract_pixel_table_devices(html_text: str) -> List[Dict[str, str]]:
    """Extracts (device, model, product) entries from Android Developers Pixel Beta HTML tables."""
    devices: List[Dict[str, str]] = []
    pattern = re.compile(r'<tr\s+id="([a-zA-Z0-9_-]+)"[^>]*>\s*<td[^>]*>(.*?)</td>', re.IGNORECASE | re.DOTALL)
    for match in pattern.finditer(html_text):
        codename = normalize_pif_device(match.group(1))
        raw_model = re.sub(r"<[^>]+>", "", match.group(2))
        model = RE_WHITESPACE.sub(" ", raw_model).strip()
        if codename and model:
            devices.append({
                "device": codename,
                "model": model,
                "product": f"{codename}_beta",
            })
    return devices

async def fetch_pif_devices_and_metadata(http_client: httpx.AsyncClient) -> Dict[str, Any]:
    """Crawls Android Developers, Flash Station, and Pixel Security Bulletin metadata."""
    versions_resp = await http_client.get("https://developer.android.com/about/versions")
    versions_resp.raise_for_status()
    versions_html = versions_resp.text

    latest_beta = None
    lines = versions_html.splitlines()
    for idx, line in enumerate(lines):
        if 'data-icon="preview' in line:
            window = "\n".join(lines[max(0, idx - 4):min(len(lines), idx + 3)])
            m = re.search(r'href="(/about/versions/[^"]*[0-9])"', window)
            if m:
                latest_beta = m.group(1)
                break

    if not latest_beta:
        version_links = re.findall(r'href="(/about/versions/[0-9]{2})"', versions_html)
        if version_links:
            latest_beta = sorted(set(version_links), reverse=True)[0]

    if not latest_beta:
        raise ValueError("Could not locate latest Android Beta URL on developer.android.com.")

    latest_resp = await http_client.get(f"https://developer.android.com{latest_beta}")
    latest_resp.raise_for_status()
    latest_html = latest_resp.text

    download_links = [
        lnk for lnk in re.findall(r'href="([^"]*download[^"]*)"', latest_html)
        if "ota" not in lnk.lower()
    ]
    ota_links = re.findall(r'href="([^"]*download-ota[^"]*)"', latest_html)

    fi_devices: List[Dict[str, str]] = []
    ota_devices: List[Dict[str, str]] = []

    if download_links:
        fi_path = sorted(set(download_links), reverse=True)[0]
        fi_url = fi_path if fi_path.startswith("http") else f"https://developer.android.com{fi_path}"
        fi_resp = await http_client.get(fi_url)
        if fi_resp.status_code == 200:
            fi_devices = _extract_pixel_table_devices(fi_resp.text)

    if ota_links:
        ota_path = sorted(set(ota_links), reverse=True)[0]
        ota_url = ota_path if ota_path.startswith("http") else f"https://developer.android.com{ota_path}"
        ota_resp = await http_client.get(ota_url)
        if ota_resp.status_code == 200:
            ota_devices = _extract_pixel_table_devices(ota_resp.text)

    primary_devices = ota_devices if len(ota_devices) > len(fi_devices) else fi_devices
    secondary_devices = fi_devices if primary_devices is ota_devices else ota_devices

    merged_by_dev: Dict[str, Dict[str, str]] = {}
    for item in primary_devices + secondary_devices:
        if item["device"] not in merged_by_dev:
            merged_by_dev[item["device"]] = item

    available_devices = ensure_bluejay_in_devices(list(merged_by_dev.values()))

    flash_resp = await http_client.get("https://flash.android.com/")
    flash_resp.raise_for_status()
    api_key_match = re.search(r'<body[^>]*data-client-config="[^"]*?;([^;&"]+)', flash_resp.text)
    if not api_key_match:
        raise ValueError("Failed to extract Flash Tool API key from flash.android.com.")
    api_key = api_key_match.group(1)

    secbull_html = ""
    try:
        sec_resp = await http_client.get("https://source.android.com/docs/security/bulletin/pixel")
        if sec_resp.status_code == 200:
            secbull_html = sec_resp.text
    except Exception as sec_err:
        logger.warning(f"Failed to fetch Pixel Security Bulletin HTML: {sec_err}")

    return {
        "latest_beta": latest_beta,
        "available_devices": available_devices,
        "api_key": api_key,
        "secbull_html": secbull_html,
    }

async def generate_pif_for_device(target_device: Optional[str] = None) -> Dict[str, Any]:
    """Generates pif.json payload for the target Pixel device (defaults to bluejay) and caches it in MongoDB."""
    device = normalize_pif_device(target_device)

    async with PIF_REFRESH_LOCK:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as http_client:
            meta = await fetch_pif_devices_and_metadata(http_client)
            available_devices = meta["available_devices"]

            device_info = next((d for d in available_devices if d["device"] == device), None)
            if not device_info:
                raise ValueError(f"Device '{device}' not found in available Pixel Beta devices.")

            model = device_info["model"]
            product = device_info["product"]
            first_api_level = get_pif_first_api_level(device)

            builds_url = f"https://content-flashstation-pa.googleapis.com/v1/builds?product={product}&key={meta['api_key']}"
            builds_resp = await http_client.get(builds_url, headers={"Referer": "https://flash.android.com"})
            builds_resp.raise_for_status()
            builds_json = builds_resp.json()

            builds = builds_json.get("flashstationBuild") or builds_json.get("builds") or []
            latest_canary = None
            for b in reversed(builds):
                preview_meta = b.get("previewMetadata") or {}
                if preview_meta.get("canary") is True or b.get("canary") is True:
                    latest_canary = b
                    break

            if not latest_canary:
                raise ValueError(f"No Canary build found in Flash Station API for '{product}'.")

            preview_meta = latest_canary.get("previewMetadata") or {}
            build_id_name = latest_canary.get("releaseCandidateName") or ""
            incremental = latest_canary.get("buildId") or ""
            release_name = preview_meta.get("releaseTrackVersionName") or latest_canary.get("releaseTrackVersionName") or ""
            canary_raw_id = preview_meta.get("id") or latest_canary.get("id") or ""

            if not build_id_name or not incremental:
                raise ValueError(f"Failed to extract build info from Canary entry for '{product}'.")

            canary_id_clean = re.sub(r"^canary-", "", canary_raw_id)
            canary_id_short = (
                f"{canary_id_clean[:4]}-{canary_id_clean[4:]}"
                if len(canary_id_clean) >= 4 else canary_id_clean
            )

            security_patch = ""
            if meta["secbull_html"] and canary_id_short:
                sec_match = re.search(
                    rf"<td>\s*({re.escape(canary_id_short)}[^<\s]*)\s*</td>",
                    meta["secbull_html"],
                    re.IGNORECASE
                )
                if sec_match:
                    security_patch = sec_match.group(1).strip()

            if not security_patch:
                security_patch = f"{canary_id_short}-05" if canary_id_short else ""

            release_match = re.search(r"([0-9]+)", release_name)
            release_num = release_match.group(1) if release_match else ""
            fingerprint = f"google/{product}/{device}:CANARY/{build_id_name}/{incremental}:user/release-keys"

            pif_payload = {
                "MANUFACTURER": "Google",
                "BRAND": "google",
                "DEVICE": device,
                "PRODUCT": product,
                "MODEL": model,
                "FINGERPRINT": fingerprint,
                "SECURITY_PATCH": security_patch,
                "FIRST_API_LEVEL": first_api_level,
            }

            now_str = get_now_iso()
            cache_doc = {
                "device": device,
                "model": model,
                "product": product,
                "release": release_num,
                "build_id": build_id_name,
                "incremental": incremental,
                "latest_beta": meta["latest_beta"],
                "pif": pif_payload,
                "updated_at": now_str,
            }

            try:
                db.pif_cache.update_one({"device": device}, {"$set": cache_doc}, upsert=True)
                db.scraper_config.update_one(
                    {"type": "pif_config"},
                    {
                        "$set": {
                            "type": "pif_config",
                            "available_devices": available_devices,
                            "devices_updated_at": now_str,
                        },
                        "$setOnInsert": {"selected_device": PIF_DEFAULT_DEVICE},
                    },
                    upsert=True,
                )
            except Exception as dbe:
                logger.warning(f"Failed to persist PIF cache to MongoDB: {dbe}")

            return {
                "device": device,
                "model": model,
                "product": product,
                "release": release_num,
                "latest_beta": meta["latest_beta"],
                "updated_at": now_str,
                "pif": pif_payload,
                "available_devices": available_devices,
            }

def get_pif_config_doc() -> Dict[str, Any]:
    """Returns PIF configuration from MongoDB, ensuring bluejay is always default and available."""
    try:
        cfg = db.scraper_config.find_one({"type": "pif_config"}) or {}
    except Exception:
        cfg = {}
    selected_device = normalize_pif_device(cfg.get("selected_device"))
    available_devices = ensure_bluejay_in_devices(cfg.get("available_devices") or PIF_FALLBACK_DEVICES)
    return {
        "selected_device": selected_device,
        "available_devices": available_devices,
        "devices_updated_at": cfg.get("devices_updated_at"),
    }

async def background_pif_refresh_loop():
    """Periodically refreshes cached pif.json for bluejay and the selected Pixel device."""
    logger.info("Background PIF.json refresh loop started.")
    await asyncio.sleep(5)
    while True:
        try:
            cfg = get_pif_config_doc()
            targets = [PIF_DEFAULT_DEVICE]
            if cfg["selected_device"] != PIF_DEFAULT_DEVICE:
                targets.append(cfg["selected_device"])
            for dev in targets:
                try:
                    res = await generate_pif_for_device(dev)
                    logger.info(f"Refreshed pif.json for {dev} ({res['pif'].get('FINGERPRINT')})")
                except Exception as dev_err:
                    logger.warning(f"Background PIF refresh failed for '{dev}': {dev_err}")
        except Exception as e:
            logger.error(f"Error in background PIF refresh loop: {e}")

        await asyncio.sleep(21600)

# ==========================================
# 8. FASTAPI APPLICATION & LIFESPAN
# ==========================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing Keybox database...")
    init_db()
    migrate_existing_keyboxes_to_base64()
    reclassify_all_stored_keyboxes()
    asyncio.create_task(update_attestation_status_loop())
    asyncio.create_task(verify_stored_keyboxes_loop())
    asyncio.create_task(background_sources_scraper_loop())
    asyncio.create_task(background_pif_refresh_loop())
    yield

app = FastAPI(
    title="Keybox Attestation Verifier & Pool Manager API",
    version="1.0.0",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==========================================
# 9. REST API DATA MODELS & ENDPOINTS
# ==========================================
class KeyboxSourcesScrapeRequest(BaseModel):
    sources: Optional[List[Any]] = None

class SingleSourceScrapeRequest(BaseModel):
    url: str
    name: Optional[str] = None

class KeyboxSourcesConfig(BaseModel):
    sources: List[Any]

class KeyboxCheckRequest(BaseModel):
    xml_content: str = Field(..., min_length=10)

class DownloadConfigRequest(BaseModel):
    mode: str = "random"  # "random" | "selected"
    selected_serial: Optional[str] = None

class PifConfigRequest(BaseModel):
    device: str = PIF_DEFAULT_DEVICE

class PifRefreshRequest(BaseModel):
    device: Optional[str] = None

@app.get("/api/stats")
def api_get_stats():
    """Returns overview statistics with Strong, Softban, Revoked counts."""
    try:
        if db.keyboxes.count_documents({"status": "VALID"}) > 0:
            reclassify_all_stored_keyboxes()

        total = db.keyboxes.count_documents({})
        strong = db.keyboxes.count_documents({"status": "STRONG"})
        softban = db.keyboxes.count_documents({"status": "SOFTBAN"})
        revoked = db.keyboxes.count_documents({"status": "REVOKED"})
        invalid = db.keyboxes.count_documents({"status": "INVALID"})

        pool_meta = db.scraper_config.find_one({"type": "pool_meta"}) or {}
        last_pool_check = pool_meta.get("last_checked_at")
        if not last_pool_check:
            latest_kb = db.keyboxes.find_one({"last_checked_at": {"$ne": None}}, sort=[("last_checked_at", -1)])
            if latest_kb:
                last_pool_check = latest_kb.get("last_checked_at")

        sources_cfg = db.scraper_config.find_one({"type": "sources_scraper"}) or {}
        sources_count = len(sources_cfg.get("sources") or [])
        return {
            "total_pool": total,
            "strong_keyboxes": strong,
            "softban_keyboxes": softban,
            "revoked_keyboxes": revoked,
            "invalid_keyboxes": invalid,
            "valid_keyboxes": strong + softban,
            "sources_monitored": sources_count,
            "last_sources_run": sources_cfg.get("last_run_at"),
            "last_pool_check": last_pool_check
        }
    except Exception as e:
        logger.error(f"Error fetching stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/keyboxes/recheck")
def api_recheck_keyboxes_pool():
    """Manually triggers full re-validation of all keyboxes in the database pool."""
    try:
        return recheck_all_keyboxes()
    except Exception as e:
        logger.error(f"Error re-checking keybox pool: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/keybox/check")
def api_check_keybox(req: KeyboxCheckRequest):
    """Parses, validates, and stores a keybox XML to the active database pool if valid."""
    try:
        res = validate_keybox_xml(req.xml_content)
        status_str = res.get("status", "INVALID")
        serial = res.get("serialNumber", "unknown")
        is_revoked = res.get("revoked", False) or status_str == "REVOKED"
        is_valid = status_str in ["STRONG", "SOFTBAN"] and not is_revoked
        saved, is_duplicate, duplicate_warning = False, False, None

        if is_valid:
            try:
                now_str = get_now_iso()
                existing = db.keyboxes.find_one({"serial_number": serial})
                if existing:
                    is_duplicate = True
                    first_added = existing.get("created_at") or "previously"
                    duplicate_warning = f"Duplicate Keybox: Serial '{serial}' is already present in your pool (First added: {first_added}). Status has been updated."
                    if existing.get("device_id"):
                        res["deviceId"] = existing.get("device_id")

                doc = build_keybox_record(res, req.xml_content, now_str, "Web Verification", None, existing)
                db.keyboxes.update_one({"serial_number": serial}, {"$set": doc}, upsert=True)
                saved = True
            except Exception as dbe:
                logger.error(f"Failed to save keybox to database: {dbe}")
        else:
            # Revoked, invalid, or expired keyboxes are not saved to the keybox pool
            try:
                existing = db.keyboxes.find_one({"serial_number": serial})
                if existing and existing.get("device_id"):
                    res["deviceId"] = existing.get("device_id")
            except Exception:
                pass

        res["isDuplicate"] = is_duplicate
        res["duplicateWarning"] = duplicate_warning

        return {
            "success": is_valid,
            "status": status_str,
            "is_duplicate": is_duplicate,
            "duplicate_warning": duplicate_warning,
            "result": res,
            "saved": saved
        }
    except Exception as e:
        logger.error(f"Keybox validation endpoint exception: {e}")
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/keyboxes")
def api_get_keyboxes():
    """Retrieve all stored keyboxes: STRONG (newest first) -> SOFTBAN (newest first) -> REVOKED (newest first) -> INVALID (newest first). Auto-purges 24h expired revoked/invalid keys."""
    try:
        purge_expired_revoked_keyboxes()
        kbs = list(db.keyboxes.find())

        # 1. Sort by created_at descending (latest added first)
        kbs.sort(key=lambda k: k.get("created_at") or "", reverse=True)

        # 2. Stable sort by status hierarchy: STRONG (0) -> SOFTBAN/VALID (1) -> REVOKED (2) -> EXPIRED (3) -> INVALID/Other (4)
        def status_rank(k):
            st = (k.get("status") or "").upper()
            if st == "STRONG": return 0
            if st in ["SOFTBAN", "VALID"]: return 1
            if st == "REVOKED": return 2
            if st == "EXPIRED": return 3
            return 4

        kbs.sort(key=status_rank)

        serialized = []
        for kb in kbs:
            doc = serialize_doc(kb)
            doc["xml_content"] = decode_base64_xml(doc.get("xml_content", ""))
            serialized.append(doc)
        return serialized
    except Exception as e:
        logger.error(f"Error fetching keyboxes: {e}")
        raise HTTPException(status_code=500, detail="Internal server error fetching keyboxes")

@app.get("/api/download/config")
def api_get_download_config():
    """Gets current download configuration (mode: 'random' | 'selected', selected_serial)."""
    try:
        cfg = db.scraper_config.find_one({"type": "download_config"}) or {}
        mode = cfg.get("mode", "random")
        selected_serial = cfg.get("selected_serial")
        selected_kb_info = None
        if mode == "selected" and selected_serial:
            kb = db.keyboxes.find_one({"serial_number": selected_serial})
            if kb:
                selected_kb_info = {
                    "serial_number": kb.get("serial_number"),
                    "device_id": kb.get("device_id", "Unknown"),
                    "status": kb.get("status", "UNKNOWN"),
                    "root_type": kb.get("root_type", "Unknown")
                }
            else:
                # Fallback if keybox was deleted
                mode = "random"
                selected_serial = None

        return {
            "mode": mode,
            "selected_serial": selected_serial,
            "selected_keybox": selected_kb_info
        }
    except Exception as e:
        logger.error(f"Error getting download config: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/download/config")
def api_set_download_config(req: DownloadConfigRequest):
    """Sets download configuration (mode: 'random' | 'selected', selected_serial)."""
    try:
        mode = req.mode if req.mode in ["random", "selected"] else "random"
        selected_serial = req.selected_serial

        if mode == "selected" and selected_serial:
            kb = db.keyboxes.find_one({"serial_number": selected_serial})
            if not kb:
                raise HTTPException(status_code=404, detail=f"Keybox with serial '{selected_serial}' not found in pool.")

        update_fields = {"type": "download_config", "mode": mode}
        if selected_serial is not None:
            update_fields["selected_serial"] = selected_serial

        db.scraper_config.update_one(
            {"type": "download_config"},
            {"$set": update_fields},
            upsert=True
        )
        return {"success": True, "mode": mode, "selected_serial": selected_serial}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error setting download config: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/download")
def api_download_keybox():
    """Download keybox.xml based on current mode ('random' or 'selected'). Decodes Base64 on the fly."""
    try:
        cfg = db.scraper_config.find_one({"type": "download_config"}) or {}
        mode = cfg.get("mode", "random")
        selected_serial = cfg.get("selected_serial")

        chosen = None
        if mode == "selected" and selected_serial:
            chosen = db.keyboxes.find_one({"serial_number": selected_serial})

        if not chosen:
            # Fallback to random candidate (Strong -> SoftBan / Valid priority)
            for query in [{"status": "STRONG"}, {"status": {"$in": ["SOFTBAN", "VALID"]}}, {}]:
                count = db.keyboxes.count_documents(query)
                if count > 0:
                    rand_offset = random.randint(0, count - 1)
                    chosen = next(db.keyboxes.find(query).skip(rand_offset).limit(1), None)
                    if chosen:
                        break

            if not chosen:
                raise HTTPException(status_code=404, detail="No keybox available in database pool.")

        raw_xml_content = chosen.get("xml_content", "")
        if not raw_xml_content:
            raise HTTPException(status_code=404, detail="Keybox XML content is empty.")

        xml_content = decode_base64_xml(raw_xml_content)
        serial = chosen.get("serial_number", "keybox")

        return Response(
            content=xml_content,
            media_type="application/xml",
            headers={
                "Content-Disposition": 'attachment; filename="keybox.xml"',
                "X-Keybox-Mode": str(mode),
                "X-Keybox-Serial": str(serial),
                "X-Keybox-Device": str(chosen.get("device_id", "Unknown")),
                "X-Keybox-Root": str(chosen.get("root_type", "Unknown")),
                "X-Keybox-Status": str(chosen.get("status", "Unknown")),
                "Access-Control-Expose-Headers": "Content-Disposition, X-Keybox-Mode, X-Keybox-Serial, X-Keybox-Device, X-Keybox-Root, X-Keybox-Status"
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error downloading keybox: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/keybox/download/{serial_number}")
@app.get("/api/keyboxes/{serial_number}/download")
def api_download_keybox_by_serial(serial_number: str):
    """Download a specific keybox.xml by serial number."""
    try:
        kb = db.keyboxes.find_one({"serial_number": serial_number})
        if not kb:
            raise HTTPException(status_code=404, detail=f"Keybox with serial '{serial_number}' not found.")
        raw_xml = kb.get("xml_content", "")
        if not raw_xml:
            raise HTTPException(status_code=404, detail="Keybox XML content is empty.")

        return Response(
            content=decode_base64_xml(raw_xml),
            media_type="application/xml",
            headers={
                "Content-Disposition": f'attachment; filename="keybox_{serial_number}.xml"',
                "X-Keybox-Serial": str(kb.get("serial_number", serial_number)),
                "X-Keybox-Device": str(kb.get("device_id", "Unknown")),
                "X-Keybox-Root": str(kb.get("root_type", "Unknown")),
                "X-Keybox-Status": str(kb.get("status", "Unknown")),
                "Access-Control-Expose-Headers": "Content-Disposition, X-Keybox-Serial, X-Keybox-Device, X-Keybox-Root, X-Keybox-Status"
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error downloading keybox by serial {serial_number}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/keyboxes/{serial_number}/check")
@app.get("/api/keyboxes/{serial_number}/details")
def api_get_keybox_check_details(serial_number: str):
    """Parses, verifies, and returns full real-time Keybox Check Details for a stored keybox."""
    try:
        kb = db.keyboxes.find_one({"serial_number": serial_number})
        if not kb:
            raise HTTPException(status_code=404, detail=f"Keybox with serial '{serial_number}' not found in pool.")
        raw_xml = kb.get("xml_content", "")
        if not raw_xml:
            raise HTTPException(status_code=404, detail="Keybox XML content is empty.")

        xml_content = decode_base64_xml(raw_xml)
        res = validate_keybox_xml(xml_content)
        if kb.get("device_id"):
            res["deviceId"] = kb.get("device_id")

        return {
            "success": True,
            "status": res.get("status", "INVALID"),
            "result": res,
            "keybox": serialize_doc(kb)
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting check details for keybox {serial_number}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/keyboxes/{serial_number}")
def api_delete_keybox(serial_number: str):
    """Delete a stored keybox by its serial number."""
    try:
        result = db.keyboxes.delete_one({"serial_number": serial_number})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Keybox not found")

        # If deleted keybox was selected in download config, reset to random mode
        cfg = db.scraper_config.find_one({"type": "download_config"})
        if cfg and cfg.get("selected_serial") == serial_number:
            db.scraper_config.update_one(
                {"type": "download_config"},
                {"$set": {"mode": "random", "selected_serial": None}}
            )

        return {"success": True, "message": "Keybox deleted successfully."}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting keybox: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/keybox/sources/run")
async def api_run_sources_scraper(req: KeyboxSourcesScrapeRequest):
    """Scrapes keybox XML files from specified or configured raw URL sources."""
    try:
        config_doc = db.scraper_config.find_one({"type": "sources_scraper"}) or {}
        saved_sources = config_doc.get("sources") or []
        sources = req.sources or saved_sources
        if not sources:
            raise HTTPException(status_code=400, detail="No sources configured or provided.")

        results = await run_sources_keybox_scraper(sources)
        now_str = get_now_iso()

        updated_sources_map = {}
        for sc in saved_sources:
            name, url, stype, inv, last_sc, scan_st = parse_source_config(sc)
            if url:
                updated_sources_map[url] = {"name": name, "url": url, "type": stype, "interval": inv, "last_scraped_at": last_sc, "scan_status": scan_st}

        by_source = results.get("by_source", {})
        for src in sources:
            name, url, stype, inv, _, _ = parse_source_config(src)
            if url:
                source_res = by_source.get(name, {})
                scraped_count = source_res.get("scraped_files", 0)
                status_txt = f"OK (Found {scraped_count} candidate(s))" if source_res.get("status") == "completed" else (source_res.get("error") or "Scan Failed")
                if url in updated_sources_map:
                    if isinstance(src, dict):
                        if src.get("name"): updated_sources_map[url]["name"] = src["name"]
                        if src.get("type"): updated_sources_map[url]["type"] = src["type"]
                        if "interval" in src: updated_sources_map[url]["interval"] = inv
                    updated_sources_map[url]["last_scraped_at"] = now_str
                    updated_sources_map[url]["scan_status"] = status_txt
                else:
                    updated_sources_map[url] = {"name": name, "url": url, "type": stype, "interval": inv, "last_scraped_at": now_str, "scan_status": status_txt}

        db.scraper_config.update_one(
            {"type": "sources_scraper"},
            {
                "$set": {"type": "sources_scraper", "sources": list(updated_sources_map.values()), "last_run_at": now_str},
                "$unset": {"last_results": ""}
            },
            upsert=True
        )
        return {"success": True, "results": results}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error running Sources Scraper: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/keybox/sources/scrape-url")
async def api_scrape_single_url(req: SingleSourceScrapeRequest):
    """Scrapes and tests a single raw URL immediately."""
    try:
        url = normalize_source_url(req.url)
        if not url:
            raise HTTPException(status_code=400, detail="URL is required.")

        name = req.name or url
        results = await run_sources_keybox_scraper([{"name": name, "url": url}])
        now_str = get_now_iso()

        by_source = results.get("by_source", {})
        source_res = by_source.get(name, {})
        scraped_count = source_res.get("scraped_files", 0)
        status_txt = f"OK (Found {scraped_count} candidate(s))" if source_res.get("status") == "completed" else (source_res.get("error") or "Scan Failed")
        stype = "specter" if ("specter" in url.lower() or "catalog" in url.lower()) else "raw_url"

        config_doc = db.scraper_config.find_one({"type": "sources_scraper"}) or {}
        saved_sources = config_doc.get("sources") or []
        found = False
        for s in saved_sources:
            if s.get("url") == url:
                s["last_scraped_at"] = now_str
                s["scan_status"] = status_txt
                found = True
                break
        if not found:
            saved_sources.append({"name": name, "url": url, "type": stype, "interval": 1.0, "last_scraped_at": now_str, "scan_status": status_txt})

        db.scraper_config.update_one(
            {"type": "sources_scraper"},
            {"$set": {"sources": saved_sources, "last_run_at": now_str}},
            upsert=True
        )
        return {"success": True, "results": results}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error testing raw URL source: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/keybox/sources/config")
def api_get_sources_config():
    """Get saved raw URL sources configuration and last run results."""
    try:
        config = db.scraper_config.find_one({"type": "sources_scraper"})
        if not config:
            return {"type": "sources_scraper", "sources": []}
        return serialize_doc(config)
    except Exception as e:
        logger.error(f"Error fetching sources config: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/keybox/sources/config")
def api_save_sources_config(cfg: KeyboxSourcesConfig):
    """Save raw URL sources and interval configurations."""
    try:
        config_doc = db.scraper_config.find_one({"type": "sources_scraper"}) or {}
        existing_sources = {}
        for sc in (config_doc.get("sources") or []):
            name, url, stype, inv, last_sc, scan_st = parse_source_config(sc)
            if url:
                existing_sources[url] = {"last_scraped_at": last_sc, "scan_status": scan_st, "type": stype}

        updated_sources = []
        for src in cfg.sources:
            name, url, stype, inv, _, _ = parse_source_config(src)
            if url:
                old_info = existing_sources.get(url, {})
                updated_sources.append({
                    "name": name,
                    "url": url,
                    "type": (src.get("type") if isinstance(src, dict) else None) or old_info.get("type") or stype,
                    "interval": inv,
                    "last_scraped_at": old_info.get("last_scraped_at"),
                    "scan_status": old_info.get("scan_status") or "Ready"
                })

        db.scraper_config.update_one(
            {"type": "sources_scraper"},
            {"$set": {"type": "sources_scraper", "sources": updated_sources}},
            upsert=True
        )
        return {"success": True, "message": "Sources configuration saved."}
    except Exception as e:
        logger.error(f"Error saving sources config: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# ==========================================
# 9B. PIF.JSON GENERATOR ENDPOINTS
# ==========================================
@app.get("/api/pif/config")
async def api_get_pif_config(device: Optional[str] = None):
    """Returns PIF configuration, selectable Pixel devices (bluejay default), and cached pif.json."""
    try:
        cfg = get_pif_config_doc()
        target_device = normalize_pif_device(device) if device else cfg["selected_device"]
        cached = db.pif_cache.find_one({"device": target_device})
        error_msg = None

        if not cached:
            try:
                generated = await generate_pif_for_device(target_device)
                cfg = get_pif_config_doc()
                cached = {
                    "device": generated["device"],
                    "model": generated["model"],
                    "product": generated["product"],
                    "release": generated["release"],
                    "latest_beta": generated["latest_beta"],
                    "updated_at": generated["updated_at"],
                    "pif": generated["pif"],
                }
            except Exception as gen_err:
                error_msg = str(gen_err)
                logger.warning(f"Initial PIF generation failed for '{target_device}': {gen_err}")

        return {
            "selected_device": cfg["selected_device"],
            "active_device": target_device,
            "available_devices": cfg["available_devices"],
            "pif": cached.get("pif") if cached else None,
            "updated_at": cached.get("updated_at") if cached else None,
            "model": cached.get("model") if cached else None,
            "product": cached.get("product") if cached else None,
            "latest_beta": cached.get("latest_beta") if cached else None,
            "error": error_msg,
        }
    except Exception as e:
        logger.error(f"Error getting PIF config: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/pif/config")
async def api_set_pif_config(req: PifConfigRequest):
    """Sets the default Pixel device for /api/pif.json (defaults to bluejay) and ensures its pif.json is cached."""
    try:
        device = normalize_pif_device(req.device)
        cfg = get_pif_config_doc()
        available_devices = cfg["available_devices"]
        known_codes = {d["device"] for d in available_devices}

        cached = db.pif_cache.find_one({"device": device})
        if not cached or device not in known_codes:
            generated = await generate_pif_for_device(device)
            available_devices = generated["available_devices"]
            cached = generated

        db.scraper_config.update_one(
            {"type": "pif_config"},
            {"$set": {"type": "pif_config", "selected_device": device}},
            upsert=True,
        )

        return {
            "success": True,
            "selected_device": device,
            "available_devices": available_devices,
            "pif": cached.get("pif"),
            "updated_at": cached.get("updated_at"),
            "model": cached.get("model"),
            "product": cached.get("product"),
        }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error(f"Error setting PIF config: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/pif/refresh")
async def api_refresh_pif(req: Optional[PifRefreshRequest] = None):
    """Forces a fresh scrape from Google for the specified or currently selected Pixel device."""
    try:
        cfg = get_pif_config_doc()
        device = normalize_pif_device(req.device) if (req and req.device) else cfg["selected_device"]
        generated = await generate_pif_for_device(device)
        return {
            "success": True,
            "selected_device": cfg["selected_device"],
            "device": generated["device"],
            "model": generated["model"],
            "product": generated["product"],
            "updated_at": generated["updated_at"],
            "available_devices": generated["available_devices"],
            "pif": generated["pif"],
        }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error(f"Error refreshing PIF: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/pif.json")
@app.get("/api/pif")
async def api_download_pif_json(device: Optional[str] = None, refresh: bool = False):
    """Serves or downloads pif.json for the specified device or configured default (bluejay)."""
    try:
        cfg = get_pif_config_doc()
        target_device = normalize_pif_device(device) if device else cfg["selected_device"]

        cached = None if refresh else db.pif_cache.find_one({"device": target_device})
        if not cached:
            generated = await generate_pif_for_device(target_device)
            pif_payload = generated["pif"]
            updated_at = generated["updated_at"]
        else:
            pif_payload = cached["pif"]
            updated_at = cached.get("updated_at", "")

        json_text = json.dumps(pif_payload, indent=2) + "\n"
        return Response(
            content=json_text,
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="pif.json"',
                "X-PIF-Device": target_device,
                "X-PIF-Model": str(pif_payload.get("MODEL", "")),
                "X-PIF-Updated-At": str(updated_at),
                "Access-Control-Expose-Headers": "Content-Disposition, X-PIF-Device, X-PIF-Model, X-PIF-Updated-At",
            },
        )
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        logger.error(f"Error serving pif.json: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# ==========================================
# 10. FRONTEND STATIC FILE SERVING
# ==========================================
if not os.path.exists(STATIC_DIR):
    os.makedirs(STATIC_DIR)

@app.get("/")
def serve_index():
    index_file = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return {"message": "Keybox Checker service running! Static frontend initializing."}

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True, access_log=False)
