#!/usr/bin/env python3
"""Host-only Read-Only OKX Account, Position & Stop-Loss Monitor Exporter.

Reads ~/.hermes/okx.env strictly on the host (NEVER mounted into Docker),
queries read-only OKX V5 endpoints (config, balance, funding, positions, and
pending stop-loss algo orders), and atomically writes a sanitized snapshot to
/run/user/<uid>/sam-smartmoney/myrisk.json (tmpfs, zero microSD wear).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


OKX_BASE = "https://www.okx.com"
DEFAULT_ENV_FILE = Path.home() / ".hermes" / "okx.env"


def iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def okx_ts() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def safe_float(val: Any, default: float = 0.0) -> float:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def load_okx_creds(env_file: Path) -> dict[str, str]:
    creds: dict[str, str] = {}
    if env_file.is_file():
        for ln in env_file.read_text(encoding="utf-8").splitlines():
            s = ln.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            creds[k.strip()] = v.strip().strip('"').strip("'")
    for key in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE"):
        if not creds.get(key) and os.getenv(key):
            creds[key] = os.environ[key].strip()
    return creds


def okx_get(creds: dict[str, str], path: str, params: dict[str, str] | None = None, timeout: float = 10.0) -> list[dict[str, Any]]:
    qs = ("?" + urllib.parse.urlencode(params)) if params else ""
    req_path = path + qs
    ts = okx_ts()
    msg = f"{ts}GET{req_path}".encode("utf-8")
    sign = base64.b64encode(hmac.new(creds["OKX_API_SECRET"].encode("utf-8"), msg, hashlib.sha256).digest()).decode("utf-8")
    req = urllib.request.Request(
        OKX_BASE + req_path,
        headers={
            "OK-ACCESS-KEY": creds["OKX_API_KEY"],
            "OK-ACCESS-SIGN": sign,
            "OK-ACCESS-TIMESTAMP": ts,
            "OK-ACCESS-PASSPHRASE": creds["OKX_API_PASSPHRASE"],
            "Content-Type": "application/json",
            "User-Agent": "SamTraderReadOnlyRisk/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(raw)
            raise RuntimeError(f"OKX {err_json.get('code')}: {err_json.get('msg')}") from None
        except ValueError:
            raise RuntimeError(f"HTTP {exc.code}: {raw[:120]}") from None

    if str(body.get("code")) != "0":
        raise RuntimeError(f"OKX {body.get('code')}: {body.get('msg')}")
    return body.get("data") or []


def mask_uid(uid: str) -> str:
    if len(uid) <= 6:
        return uid
    return f"{uid[:4]}…{uid[-4:]}"


def collect_myrisk(env_file: Path) -> dict[str, Any]:
    creds = load_okx_creds(env_file)
    if not all(creds.get(k) for k in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE")):
        return {
            "available": False,
            "configured": False,
            "error": "未配置 ~/.hermes/okx.env 只读密钥",
            "account": None,
            "positions": [],
            "summary": None,
        }

    try:
        cfg_rows = okx_get(creds, "/api/v5/account/config")
        cfg = cfg_rows[0] if cfg_rows else {}
        perm = str(cfg.get("perm") or "")

        bal_rows = okx_get(creds, "/api/v5/account/balance")
        b0 = bal_rows[0] if bal_rows else {}
        total_eq = safe_float(b0.get("totalEq"))
        upl_total = safe_float(b0.get("upl"))
        mgn_ratio = safe_float(b0.get("mgnRatio"), -1.0)

        usdt_avail = 0.0
        asset_details: list[dict[str, Any]] = []
        for det in b0.get("details") or []:
            eq_usd = safe_float(det.get("eqUsd"))
            ccy = str(det.get("ccy") or "")
            avail = safe_float(det.get("availBal")) or safe_float(det.get("availEq"))
            if ccy == "USDT":
                usdt_avail = avail
            if eq_usd >= 0.5:
                asset_details.append(
                    {
                        "ccy": ccy,
                        "equity": round(safe_float(det.get("eq")), 4),
                        "equityUsd": round(eq_usd, 2),
                        "availBal": round(avail, 4),
                        "frozenBal": round(safe_float(det.get("frozenBal")), 4),
                    }
                )

        # Funding balance (in case funds sit in funding wallet)
        funding_usdt = 0.0
        try:
            for fb in okx_get(creds, "/api/v5/asset/balances"):
                if str(fb.get("ccy")) == "USDT":
                    funding_usdt += safe_float(fb.get("availBal"))
        except Exception:
            pass

        # Pending Algo Stop-Loss / Take-Profit Orders on SWAP
        algo_by_inst: dict[str, list[dict[str, Any]]] = {}
        for ord_type in ("conditional", "oco", "move_order_stop"):
            try:
                rows_a = okx_get(creds, "/api/v5/trade/orders-algo-pending", {"ordType": ord_type, "instType": "SWAP"})
                for a in rows_a:
                    inst_a = str(a.get("instId") or "")
                    sl_px = safe_float(a.get("slTriggerPx"))
                    tp_px = safe_float(a.get("tpTriggerPx"))
                    if inst_a and (sl_px > 0 or tp_px > 0):
                        algo_by_inst.setdefault(inst_a, []).append(
                            {
                                "algoId": str(a.get("algoId") or ""),
                                "ordType": ord_type,
                                "posSide": str(a.get("posSide") or ""),
                                "side": str(a.get("side") or ""),
                                "sz": safe_float(a.get("sz")),
                                "slTriggerPx": sl_px if sl_px > 0 else None,
                                "tpTriggerPx": tp_px if tp_px > 0 else None,
                            }
                        )
            except Exception:
                continue

        pos_rows = okx_get(creds, "/api/v5/account/positions", {"instType": "SWAP"})
        positions_out: list[dict[str, Any]] = []
        total_notional = 0.0
        naked_count = 0
        danger_liq_count = 0

        for p in pos_rows:
            qty = safe_float(p.get("pos"))
            if abs(qty) < 1e-12:
                continue
            inst = str(p.get("instId") or "")
            symbol = inst.split("-")[0].upper()
            pos_side_raw = str(p.get("posSide") or "net")
            side = "long" if pos_side_raw == "long" else "short" if pos_side_raw == "short" else ("long" if qty > 0 else "short")
            entry_px = safe_float(p.get("avgPx"))
            mark_px = safe_float(p.get("markPx"))
            liq_px = safe_float(p.get("liqPx"))
            lev = safe_float(p.get("lever"), 1.0)
            margin_usd = safe_float(p.get("margin")) or safe_float(p.get("imr"))
            upnl_usd = safe_float(p.get("upl"))
            notional_usd = safe_float(p.get("notionalUsd")) or (abs(qty) * mark_px)
            mgn_mode = str(p.get("mgnMode") or "cross")

            dist_to_liq_pct = round(abs(mark_px - liq_px) / mark_px * 100.0, 2) if liq_px > 0 and mark_px > 0 else None
            if dist_to_liq_pct is not None and dist_to_liq_pct <= 10.0:
                danger_liq_count += 1

            # Equivalent 100x slider % relative to total equity
            equiv_slider_100x_pct = round(notional_usd / max(1.0, total_eq), 2) if total_eq > 0 else round(lev, 2)
            acct_pnl_pct = round((upnl_usd / total_eq) * 100.0, 2) if total_eq > 0 else 0.0

            algos = algo_by_inst.get(inst, [])
            sl_prices = [a["slTriggerPx"] for a in algos if a.get("slTriggerPx")]
            tp_prices = [a["tpTriggerPx"] for a in algos if a.get("tpTriggerPx")]
            has_sl = len(sl_prices) > 0
            if not has_sl:
                naked_count += 1

            total_notional += notional_usd
            positions_out.append(
                {
                    "instId": inst,
                    "symbol": symbol,
                    "side": side,
                    "marginMode": mgn_mode,
                    "leverage": round(lev, 1),
                    "qty": abs(qty),
                    "notionalUsd": round(notional_usd, 2),
                    "marginUsd": round(margin_usd, 2),
                    "equivSlider100xPct": equiv_slider_100x_pct,
                    "entryPrice": round(entry_px, 6),
                    "markPrice": round(mark_px, 6),
                    "liqPrice": round(liq_px, 6) if liq_px > 0 else None,
                    "distToLiqPct": dist_to_liq_pct,
                    "unrealizedPnlUsd": round(upnl_usd, 2),
                    "accountPnlPct": acct_pnl_pct,
                    "hasStopLossOrder": has_sl,
                    "stopLossPrices": sl_prices,
                    "takeProfitPrices": tp_prices,
                }
            )

        positions_out.sort(key=lambda x: x["notionalUsd"], reverse=True)
        effective_acct_lev = round(total_notional / total_eq, 2) if total_eq > 0 else 0.0

        return {
            "available": True,
            "configured": True,
            "error": None,
            "account": {
                "uidMasked": mask_uid(str(cfg.get("uid") or "")),
                "permission": perm,
                "readOnlyVerified": perm == "read_only",
                "posMode": str(cfg.get("posMode") or ""),
                "totalEquityUsd": round(total_eq, 2),
                "usdtAvail": round(usdt_avail, 2),
                "fundingUsdt": round(funding_usdt, 2),
                "unrealizedPnlUsd": round(upl_total, 2),
                "marginRatioPct": round(mgn_ratio * 100.0, 2) if mgn_ratio > 0 else None,
                "assets": asset_details,
            },
            "summary": {
                "openPositionCount": len(positions_out),
                "totalNotionalUsd": round(total_notional, 2),
                "effectiveAccountLeverage": effective_acct_lev,
                "nakedWithoutStopCount": naked_count,
                "dangerLiqCount": danger_liq_count,
                "riskState": (
                    "danger"
                    if (naked_count > 0 or danger_liq_count > 0 or effective_acct_lev > 3.5)
                    else "caution"
                    if len(positions_out) > 0
                    else "flat_safe"
                ),
            },
            "positions": positions_out,
        }
    except Exception as exc:
        return {
            "available": False,
            "configured": True,
            "error": str(exc),
            "account": None,
            "positions": [],
            "summary": None,
        }


def main() -> None:
    uid = os.getuid()
    parser = argparse.ArgumentParser(description="Export read-only OKX account & position snapshot to tmpfs.")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    parser.add_argument("--out-file", type=Path, default=Path(f"/run/user/{uid}/sam-smartmoney/myrisk.json"))
    args = parser.parse_args()

    started = time.time()
    data = collect_myrisk(args.env_file)
    now_ts = time.time()
    envelope = {
        "meta": {
            "generatedAt": iso_now(),
            "generatedTs": now_ts,
            "asOf": iso_now(),
            "durationMs": round((now_ts - started) * 1000.0, 1),
        },
        "data": data,
    }
    atomic_write_json(args.out_file, envelope)
    print(
        json.dumps(
            {
                "status": "ok" if data["available"] else "degraded",
                "equityUsd": data["account"]["totalEquityUsd"] if data.get("account") else None,
                "openPositions": len(data.get("positions") or []),
                "durationMs": envelope["meta"]["durationMs"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
