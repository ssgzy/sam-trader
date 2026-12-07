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


def normalize_algo_order(raw: dict[str, Any], *, from_pos_close: bool = False) -> dict[str, Any]:
    ro_raw = str(raw.get("reduceOnly") or "").strip().lower()
    return {
        "algoId": str(raw.get("algoId") or "").strip(),
        "instId": str(raw.get("instId") or "").strip(),
        "ordType": str(raw.get("ordType") or ("position_tpsl" if from_pos_close else "")).strip().lower(),
        "tdMode": str(raw.get("tdMode") or "").strip().lower(),
        "posSide": str(raw.get("posSide") or "").strip().lower(),
        "side": str(raw.get("side") or "").strip().lower(),
        "reduceOnly": ro_raw == "true",
        "sz": max(0.0, safe_float(raw.get("sz"), 0.0)),
        "closeFraction": max(0.0, safe_float(raw.get("closeFraction"), 0.0)),
        "slTriggerPx": safe_float(raw.get("slTriggerPx"), 0.0),
        "tpTriggerPx": safe_float(raw.get("tpTriggerPx"), 0.0),
        "fromPositionCloseAlgo": from_pos_close,
    }


def does_algo_close_position(
    algo: dict[str, Any],
    pos_side_raw: str,
    side: str,
    mgn_mode: str,
) -> bool:
    """Return True iff algo order genuinely closes this exact position leg."""
    expected_close_side = "sell" if side == "long" else "buy"
    if algo["tdMode"] and algo["tdMode"] != mgn_mode:
        return False

    if pos_side_raw in ("long", "short"):
        if algo["posSide"] != pos_side_raw:
            return False
        if algo["side"]:
            return algo["side"] == expected_close_side
        return bool(algo["fromPositionCloseAlgo"])

    # One-way (net) mode
    if algo["posSide"] not in ("net", ""):
        return False
    if algo["fromPositionCloseAlgo"]:
        return (not algo["side"]) or (algo["side"] == expected_close_side)
    if algo["side"] != expected_close_side:
        return False
    return bool(algo["reduceOnly"] or algo["closeFraction"] > 0)


def algo_covered_qty(algo: dict[str, Any], pos_qty: float) -> float:
    if pos_qty <= 0:
        return 0.0
    if algo["closeFraction"] > 0:
        return pos_qty * min(1.0, algo["closeFraction"])
    if algo["sz"] > 0:
        return algo["sz"]
    return 0.0


def evaluate_positions_and_stops(
    pos_rows: list[dict[str, Any]],
    pending_algos: list[dict[str, Any]],
    total_eq: float,
    algo_query_errors: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Evaluate open SWAP positions with strict closing-side & size-coverage SL audit."""
    algo_errors = algo_query_errors or []
    algos_by_inst: dict[str, list[dict[str, Any]]] = {}
    for raw_a in pending_algos:
        norm_a = raw_a if "fromPositionCloseAlgo" in raw_a else normalize_algo_order(raw_a, from_pos_close=False)
        if norm_a["instId"] and (norm_a["slTriggerPx"] > 0 or norm_a["tpTriggerPx"] > 0):
            algos_by_inst.setdefault(norm_a["instId"], []).append(norm_a)

    positions_out: list[dict[str, Any]] = []
    total_notional = 0.0
    naked_count = 0
    partial_sl_count = 0
    danger_liq_count = 0

    for p in pos_rows:
        qty_signed = safe_float(p.get("pos"))
        pos_qty = abs(qty_signed)
        if pos_qty < 1e-12:
            continue
        inst = str(p.get("instId") or "").strip()
        symbol = inst.split("-")[0].upper()
        pos_side_raw = str(p.get("posSide") or "net").strip().lower()
        side = (
            "long"
            if pos_side_raw == "long"
            else "short"
            if pos_side_raw == "short"
            else ("long" if qty_signed > 0 else "short")
        )
        entry_px = safe_float(p.get("avgPx"))
        mark_px = safe_float(p.get("markPx"))
        liq_px = safe_float(p.get("liqPx"))
        lev = safe_float(p.get("lever"), 1.0)
        margin_usd = safe_float(p.get("margin")) or safe_float(p.get("imr"))
        upnl_usd = safe_float(p.get("upl"))
        notional_usd = safe_float(p.get("notionalUsd")) or (pos_qty * mark_px)
        mgn_mode = str(p.get("mgnMode") or "cross").strip().lower()

        dist_to_liq_pct = round(abs(mark_px - liq_px) / mark_px * 100.0, 2) if liq_px > 0 and mark_px > 0 else None
        if dist_to_liq_pct is not None and dist_to_liq_pct <= 10.0:
            danger_liq_count += 1

        equiv_slider_100x_pct = round(notional_usd / max(1.0, total_eq), 2) if total_eq > 0 else round(lev, 2)
        acct_pnl_pct = round((upnl_usd / total_eq) * 100.0, 2) if total_eq > 0 else 0.0

        # Merge pending algos for this inst with position-embedded closeOrderAlgo (dedup by algoId)
        merged_by_id: dict[str, dict[str, Any]] = {}
        anon_algos: list[dict[str, Any]] = []
        for a in algos_by_inst.get(inst, []):
            cp = dict(a)
            if cp["algoId"]:
                merged_by_id[cp["algoId"]] = cp
            else:
                anon_algos.append(cp)

        for raw_ca in p.get("closeOrderAlgo") or []:
            if not isinstance(raw_ca, dict):
                continue
            ca = normalize_algo_order(raw_ca, from_pos_close=True)
            if not ca["instId"]:
                ca["instId"] = inst
            if not ca["tdMode"]:
                ca["tdMode"] = mgn_mode
            if ca["slTriggerPx"] <= 0 and ca["tpTriggerPx"] <= 0:
                continue
            if ca["algoId"] and ca["algoId"] in merged_by_id:
                ex = merged_by_id[ca["algoId"]]
                ex["closeFraction"] = max(ex["closeFraction"], ca["closeFraction"])
                ex["sz"] = max(ex["sz"], ca["sz"])
                ex["slTriggerPx"] = ex["slTriggerPx"] or ca["slTriggerPx"]
                ex["tpTriggerPx"] = ex["tpTriggerPx"] or ca["tpTriggerPx"]
                ex["fromPositionCloseAlgo"] = True
            elif ca["algoId"]:
                merged_by_id[ca["algoId"]] = ca
            else:
                anon_algos.append(ca)

        candidates = [*merged_by_id.values(), *anon_algos]
        closing_algos = [a for a in candidates if does_algo_close_position(a, pos_side_raw, side, mgn_mode)]

        sl_algos = [a for a in closing_algos if a["slTriggerPx"] > 0 and algo_covered_qty(a, pos_qty) > 0]
        tp_algos = [a for a in closing_algos if a["tpTriggerPx"] > 0 and algo_covered_qty(a, pos_qty) > 0]

        sl_covered_qty = min(pos_qty, sum(algo_covered_qty(a, pos_qty) for a in sl_algos))
        sl_coverage_pct = round((sl_covered_qty / pos_qty) * 100.0, 1) if pos_qty > 0 else 0.0
        sl_prices = [round(a["slTriggerPx"], 6) for a in sl_algos]
        tp_prices = [round(a["tpTriggerPx"], 6) for a in tp_algos]

        is_fully_covered = sl_covered_qty >= pos_qty * 0.999
        if is_fully_covered and not algo_errors:
            sl_state = "full"
            has_sl = True
        elif sl_covered_qty > 0:
            sl_state = "partial"
            has_sl = False
            naked_count += 1
            partial_sl_count += 1
        elif algo_errors:
            sl_state = "unverified"
            has_sl = False
            naked_count += 1
        else:
            sl_state = "none"
            has_sl = False
            naked_count += 1

        total_notional += notional_usd
        positions_out.append(
            {
                "instId": inst,
                "symbol": symbol,
                "side": side,
                "marginMode": mgn_mode,
                "leverage": round(lev, 1),
                "qty": pos_qty,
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
                "stopLossState": sl_state,
                "stopLossCoveredQty": round(sl_covered_qty, 6),
                "stopLossCoveragePct": sl_coverage_pct,
                "stopLossPrices": sl_prices,
                "takeProfitPrices": tp_prices,
            }
        )

    positions_out.sort(key=lambda x: x["notionalUsd"], reverse=True)
    effective_acct_lev = round(total_notional / total_eq, 2) if total_eq > 0 else 0.0
    summary = {
        "openPositionCount": len(positions_out),
        "totalNotionalUsd": round(total_notional, 2),
        "effectiveAccountLeverage": effective_acct_lev,
        "nakedWithoutStopCount": naked_count,
        "partialStopCount": partial_sl_count,
        "dangerLiqCount": danger_liq_count,
        "algoOrdersVerified": len(algo_errors) == 0,
        "riskState": (
            "danger"
            if (naked_count > 0 or danger_liq_count > 0 or effective_acct_lev > 3.5 or len(algo_errors) > 0)
            else "caution"
            if len(positions_out) > 0
            else "flat_safe"
        ),
    }
    return positions_out, summary


def collect_myrisk(env_file: Path) -> dict[str, Any]:
    creds = load_okx_creds(env_file)
    if not all(creds.get(k) for k in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE")):
        return {
            "available": False,
            "configured": False,
            "error": "未配置 ~/.hermes/okx.env 只读密钥",
            "algoWarning": None,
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
                if mgn_ratio <= 0:
                    mgn_ratio = safe_float(det.get("mgnRatio"), -1.0)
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

        # Pending Algo Stop-Loss / Take-Profit Orders on SWAP (conditional + oco)
        pending_algos: list[dict[str, Any]] = []
        algo_errors: list[str] = []
        for ord_type in ("conditional", "oco"):
            try:
                rows_a = okx_get(creds, "/api/v5/trade/orders-algo-pending", {"ordType": ord_type, "instType": "SWAP"})
                for a in rows_a:
                    pending_algos.append(normalize_algo_order(a, from_pos_close=False))
            except Exception as exc:
                algo_errors.append(f"{ord_type} 策略委托查询失败: {exc}")

        pos_rows = okx_get(creds, "/api/v5/account/positions", {"instType": "SWAP"})
        positions_out, summary = evaluate_positions_and_stops(pos_rows, pending_algos, total_eq, algo_errors)

        return {
            "available": True,
            "configured": True,
            "error": None,
            "algoWarning": "；".join(algo_errors) if algo_errors else None,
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
            "summary": summary,
            "positions": positions_out,
        }
    except Exception as exc:
        return {
            "available": False,
            "configured": True,
            "error": str(exc),
            "algoWarning": None,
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
