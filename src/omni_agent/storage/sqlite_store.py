from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

from omni_agent.connectors.base import ManualCheckLink
from omni_agent.core.funnel import FunnelAuditReport
from omni_agent.core.models import NormalizedOffer, ShoppingTask


def _model_to_dict(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {k: _model_to_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_model_to_dict(v) for v in obj]
    return obj


class SQLiteStore:
    """
    Persistent SQLite hub for tasks, current offers, price history snapshots,
    statistical funnel audits, manual check links, and human HITL decisions.
    """

    def __init__(self, db_path: str | Path = "data/shopping_hub.db") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                INSERT OR IGNORE INTO schema_migrations (version, name) VALUES (1, 'initial_schema');
                INSERT OR IGNORE INTO schema_migrations (version, name) VALUES (2, 'wal_and_channel_metrics');

                CREATE TABLE IF NOT EXISTS harvest_run_metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    status_code INTEGER NOT NULL DEFAULT 200,
                    offers_raw INTEGER NOT NULL DEFAULT 0,
                    offers_valid INTEGER NOT NULL DEFAULT 0,
                    antibot_hit INTEGER NOT NULL DEFAULT 0,
                    elapsed_ms INTEGER NOT NULL DEFAULT 0,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_metrics_channel
                    ON harvest_run_metrics(channel, id DESC);
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    raw_query TEXT NOT NULL,
                    canonical_mpns_json TEXT NOT NULL DEFAULT '[]',
                    queries_i18n_json TEXT NOT NULL DEFAULT '{}',
                    category TEXT NOT NULL DEFAULT 'general',
                    allowed_conditions_json TEXT NOT NULL DEFAULT '[]',
                    max_budget_uah REAL,
                    target_price_uah REAL,
                    urgency_days INTEGER NOT NULL DEFAULT 14,
                    estimated_weight_kg REAL NOT NULL DEFAULT 1.5,
                    volumetric_factor REAL NOT NULL DEFAULT 1.0,
                    customs_mode TEXT NOT NULL DEFAULT 'standard_150eur',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    human_notes TEXT NOT NULL DEFAULT '',
                    task_json TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                INSERT OR IGNORE INTO schema_migrations (version, name) VALUES (3, 'canonical_products_hierarchy');

                CREATE TABLE IF NOT EXISTS canonical_products (
                    canonical_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL DEFAULT '',
                    brand TEXT NOT NULL DEFAULT '',
                    mpn TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'general',
                    display_name TEXT NOT NULL,
                    primary_image_url TEXT NOT NULL DEFAULT '',
                    local_image_path TEXT NOT NULL DEFAULT '',
                    min_landed_uah REAL,
                    offers_count INTEGER NOT NULL DEFAULT 0,
                    channels_json TEXT NOT NULL DEFAULT '[]',
                    specs_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_canonical_products_task
                    ON canonical_products(task_id);

                CREATE TABLE IF NOT EXISTS offers_current (
                    offer_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    canonical_id TEXT NOT NULL DEFAULT '',
                    channel TEXT NOT NULL,
                    route_country TEXT NOT NULL,
                    store_name TEXT NOT NULL DEFAULT '',
                    trust_tier INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    price_raw REAL NOT NULL,
                    currency TEXT NOT NULL,
                    realistic_landed_uah REAL NOT NULL,
                    base_landed_uah REAL NOT NULL,
                    effective_quality_score REAL NOT NULL,
                    quality_score REAL NOT NULL,
                    channel_score REAL NOT NULL,
                    topsis_score REAL NOT NULL,
                    is_pareto INTEGER NOT NULL DEFAULT 0,
                    deal_badge TEXT NOT NULL,
                    discount_vs_median_pct REAL NOT NULL DEFAULT 0.0,
                    condition_code TEXT NOT NULL,
                    warranty_months INTEGER NOT NULL DEFAULT 0,
                    delivery_days INTEGER NOT NULL DEFAULT 0,
                    verification_status TEXT NOT NULL,
                    offer_json TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_offers_current_task
                    ON offers_current(task_id);

                CREATE TABLE IF NOT EXISTS price_history_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    offer_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    realistic_landed_uah REAL NOT NULL,
                    price_raw REAL NOT NULL,
                    currency TEXT NOT NULL,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_price_history_offer
                    ON price_history_snapshots(offer_id, recorded_at);

                CREATE TABLE IF NOT EXISTS funnel_audits (
                    task_id TEXT PRIMARY KEY,
                    total_raw_offers INTEGER NOT NULL,
                    after_semantic_sieve INTEGER NOT NULL,
                    reference_median_uah REAL NOT NULL,
                    iqr_q1_uah REAL NOT NULL,
                    iqr_q3_uah REAL NOT NULL,
                    iqr_uah REAL NOT NULL,
                    pruned_summary_uk TEXT NOT NULL DEFAULT '',
                    audit_json TEXT NOT NULL,
                    top_chart_json TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS manual_check_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    route_country TEXT NOT NULL,
                    reason_status TEXT NOT NULL DEFAULT '',
                    breakeven_max_foreign_price REAL,
                    currency TEXT NOT NULL DEFAULT 'UAH',
                    breakeven_hint_uk TEXT NOT NULL DEFAULT '',
                    direct_search_url TEXT NOT NULL,
                    link_json TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_manual_links_task
                    ON manual_check_links(task_id);

                CREATE TABLE IF NOT EXISTS human_decisions (
                    offer_id TEXT PRIMARY KEY,
                    decision TEXT NOT NULL DEFAULT 'PENDING',
                    target_price_uah REAL,
                    notes TEXT NOT NULL DEFAULT '',
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                INSERT OR IGNORE INTO schema_migrations (version, name) VALUES (4, 'entity_embeddings_vector_store');

                CREATE TABLE IF NOT EXISTS entity_embeddings (
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    space TEXT NOT NULL DEFAULT 'text',
                    model TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    text_hash TEXT NOT NULL,
                    vector_blob BLOB NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (entity_type, entity_id, space)
                );
                CREATE INDEX IF NOT EXISTS idx_embeddings_type_space
                    ON entity_embeddings(entity_type, space);

                INSERT OR IGNORE INTO schema_migrations (version, name) VALUES (5, 'preference_feedback_and_deal_alerts');

                CREATE TABLE IF NOT EXISTS user_preference_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    offer_id TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'general',
                    channel TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    brand TEXT NOT NULL DEFAULT '',
                    price_uah REAL,
                    tokens_json TEXT NOT NULL DEFAULT '[]',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_pref_feedback_cat
                    ON user_preference_feedback(category, action);
                CREATE INDEX IF NOT EXISTS idx_pref_feedback_offer
                    ON user_preference_feedback(offer_id);

                CREATE TABLE IF NOT EXISTS sent_deal_alerts (
                    alert_key TEXT PRIMARY KEY,
                    offer_id TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT '',
                    alert_type TEXT NOT NULL DEFAULT 'instant',
                    discount_pct REAL,
                    landed_uah REAL,
                    sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(offers_current)").fetchall()
            }
            if "canonical_id" not in cols:
                self._conn.execute(
                    "ALTER TABLE offers_current ADD COLUMN canonical_id TEXT NOT NULL DEFAULT ''"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_offers_current_canonical ON offers_current(canonical_id)"
            )

    def upsert_task(self, task: ShoppingTask) -> None:
        task_dict = task.model_dump(mode="json")
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO tasks (
                    task_id, raw_query, canonical_mpns_json, queries_i18n_json,
                    category, allowed_conditions_json, max_budget_uah, target_price_uah,
                    urgency_days, estimated_weight_kg, volumetric_factor, customs_mode,
                    status, human_notes, task_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(task_id) DO UPDATE SET
                    raw_query = excluded.raw_query,
                    canonical_mpns_json = excluded.canonical_mpns_json,
                    queries_i18n_json = excluded.queries_i18n_json,
                    category = excluded.category,
                    allowed_conditions_json = excluded.allowed_conditions_json,
                    max_budget_uah = excluded.max_budget_uah,
                    target_price_uah = excluded.target_price_uah,
                    urgency_days = excluded.urgency_days,
                    estimated_weight_kg = excluded.estimated_weight_kg,
                    volumetric_factor = excluded.volumetric_factor,
                    customs_mode = excluded.customs_mode,
                    status = excluded.status,
                    human_notes = excluded.human_notes,
                    task_json = excluded.task_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    task.task_id,
                    task.raw_query,
                    json.dumps(task.canonical_mpns, ensure_ascii=False),
                    json.dumps(task.queries_i18n, ensure_ascii=False),
                    task.category,
                    json.dumps([c.value for c in task.allowed_conditions], ensure_ascii=False),
                    task.max_budget_uah,
                    task.target_price_uah,
                    task.urgency_days,
                    task.estimated_weight_kg,
                    task.volumetric_factor,
                    task.customs_mode.value,
                    task.status,
                    task.human_notes,
                    json.dumps(task_dict, ensure_ascii=False),
                ),
            )

    def list_tasks(self, status: Optional[str] = None) -> list[ShoppingTask]:
        if status is not None:
            rows = self._conn.execute(
                "SELECT task_json FROM tasks WHERE status = ? ORDER BY updated_at DESC",
                (status,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT task_json FROM tasks ORDER BY updated_at DESC"
            ).fetchall()
        return [ShoppingTask.model_validate_json(row["task_json"]) for row in rows]

    def get_task(self, task_id: str) -> Optional[ShoppingTask]:
        row = self._conn.execute(
            "SELECT task_json FROM tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if not row:
            return None
        return ShoppingTask.model_validate_json(row["task_json"])

    def save_task_results(
        self,
        task_id: str,
        ranked_offers: list[NormalizedOffer],
        manual_links: list[ManualCheckLink],
        audit: FunnelAuditReport,
        top_chart: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """
        Saves current ranked offers, history snapshots, funnel audit, top-chart quartet,
        and manual check links. Preserves `human_decisions` across re-harvests.
        Returns price-drop / target-price alert dicts.
        """
        prev_rows = self._conn.execute(
            "SELECT offer_id, realistic_landed_uah FROM offers_current WHERE task_id = ?",
            (task_id,),
        ).fetchall()
        prev_prices: dict[str, float] = {
            r["offer_id"]: float(r["realistic_landed_uah"]) for r in prev_rows
        }

        # Also check most recent snapshot for offers that might have rotated out previously
        snap_rows = self._conn.execute(
            """
            SELECT offer_id, realistic_landed_uah
            FROM price_history_snapshots
            WHERE task_id = ?
            ORDER BY id DESC
            """,
            (task_id,),
        ).fetchall()
        for sr in snap_rows:
            if sr["offer_id"] not in prev_prices:
                prev_prices[sr["offer_id"]] = float(sr["realistic_landed_uah"])

        task_row = self._conn.execute(
            "SELECT target_price_uah FROM tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        target_price_uah: Optional[float] = (
            float(task_row["target_price_uah"])
            if task_row is not None and task_row["target_price_uah"] is not None
            else None
        )

        # Deduplicate ranked_offers + human_review_deals preserving ranked order
        offers_to_save: list[NormalizedOffer] = []
        seen_ids: set[str] = set()
        for off in list(ranked_offers) + list(audit.human_review_deals):
            if off.offer_id not in seen_ids:
                seen_ids.add(off.offer_id)
                offers_to_save.append(off)

        alerts: list[dict[str, Any]] = []
        for off in offers_to_save:
            cur_price = float(off.landed_cost.realistic_landed_uah)
            prev_price = prev_prices.get(off.offer_id)
            dropped_vs_prev = prev_price is not None and cur_price < prev_price - 0.01
            hit_target = target_price_uah is not None and target_price_uah > 0 and cur_price <= target_price_uah

            if dropped_vs_prev or hit_target:
                drop_uah = round((prev_price - cur_price), 2) if prev_price is not None else 0.0
                drop_pct = round((drop_uah / prev_price) * 100.0, 1) if prev_price and prev_price > 0 else 0.0
                if dropped_vs_prev and hit_target:
                    alert_type = "PRICE_DROP_AND_TARGET_HIT"
                    msg_uk = (
                        f"Зниження ціни -{round(drop_uah)} ₴ (-{drop_pct:.1f}%) і досягнуто ціль "
                        f"≤ {round(target_price_uah or 0)} ₴: {off.title} ({round(cur_price)} ₴)"
                    )
                elif dropped_vs_prev:
                    alert_type = "PRICE_DROP_VS_PREVIOUS"
                    msg_uk = (
                        f"Ціна знизилась з {round(prev_price or 0)} ₴ до {round(cur_price)} ₴ "
                        f"(-{round(drop_uah)} ₴ / -{drop_pct:.1f}%): {off.title}"
                    )
                else:
                    alert_type = "TARGET_PRICE_REACHED"
                    msg_uk = (
                        f"Досягнуто цільову ціну ≤ {round(target_price_uah or 0)} ₴: "
                        f"{off.title} за {round(cur_price)} ₴ ({off.channel})"
                    )
                alerts.append(
                    {
                        "alert_type": alert_type,
                        "task_id": task_id,
                        "offer_id": off.offer_id,
                        "title": off.title,
                        "channel": off.channel,
                        "previous_price_uah": round(prev_price, 2) if prev_price is not None else None,
                        "current_price_uah": round(cur_price, 2),
                        "target_price_uah": target_price_uah,
                        "drop_uah": drop_uah,
                        "drop_pct": drop_pct,
                        "url": off.url,
                        "message_uk": msg_uk,
                    }
                )

        serialized_top_chart = _model_to_dict(top_chart)
        serialized_audit = audit.model_dump(mode="json")

        with self._conn:
            self._conn.execute("DELETE FROM offers_current WHERE task_id = ?", (task_id,))
            for off in offers_to_save:
                off_json = off.model_dump_json()
                self._conn.execute(
                    """
                    INSERT INTO offers_current (
                        offer_id, task_id, canonical_id, channel, route_country, store_name, trust_tier,
                        title, url, price_raw, currency, realistic_landed_uah, base_landed_uah,
                        effective_quality_score, quality_score, channel_score, topsis_score,
                        is_pareto, deal_badge, discount_vs_median_pct, condition_code,
                        warranty_months, delivery_days, verification_status, offer_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        off.offer_id,
                        task_id,
                        off.canonical_id,
                        off.channel,
                        off.route_country,
                        off.store_name,
                        int(off.trust_tier.value),
                        off.title,
                        off.url,
                        float(off.price_raw),
                        off.currency,
                        float(off.landed_cost.realistic_landed_uah),
                        float(off.landed_cost.base_landed_uah),
                        float(off.effective_quality_score),
                        float(off.quality_score),
                        float(off.channel_score),
                        float(off.topsis_score),
                        1 if off.is_pareto else 0,
                        off.deal_badge.value,
                        float(off.discount_vs_median_pct),
                        off.condition.code.value,
                        int(off.warranty_months),
                        int(off.delivery_days),
                        off.verification_status.value,
                        off_json,
                    ),
                )
                self._conn.execute(
                    """
                    INSERT INTO price_history_snapshots (
                        offer_id, task_id, channel, realistic_landed_uah, price_raw, currency
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        off.offer_id,
                        task_id,
                        off.channel,
                        float(off.landed_cost.realistic_landed_uah),
                        float(off.price_raw),
                        off.currency,
                    ),
                )

            self._conn.execute(
                """
                INSERT INTO funnel_audits (
                    task_id, total_raw_offers, after_semantic_sieve, reference_median_uah,
                    iqr_q1_uah, iqr_q3_uah, iqr_uah, pruned_summary_uk, audit_json, top_chart_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(task_id) DO UPDATE SET
                    total_raw_offers = excluded.total_raw_offers,
                    after_semantic_sieve = excluded.after_semantic_sieve,
                    reference_median_uah = excluded.reference_median_uah,
                    iqr_q1_uah = excluded.iqr_q1_uah,
                    iqr_q3_uah = excluded.iqr_q3_uah,
                    iqr_uah = excluded.iqr_uah,
                    pruned_summary_uk = excluded.pruned_summary_uk,
                    audit_json = excluded.audit_json,
                    top_chart_json = excluded.top_chart_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    task_id,
                    audit.total_raw_offers,
                    audit.after_semantic_sieve,
                    audit.reference_median_uah,
                    audit.iqr_q1_uah,
                    audit.iqr_q3_uah,
                    audit.iqr_uah,
                    audit.pruned_summary_uk,
                    json.dumps(serialized_audit, ensure_ascii=False),
                    json.dumps(serialized_top_chart, ensure_ascii=False),
                ),
            )

            self._conn.execute("DELETE FROM manual_check_links WHERE task_id = ?", (task_id,))
            for link in manual_links:
                self._conn.execute(
                    """
                    INSERT INTO manual_check_links (
                        task_id, channel, route_country, reason_status,
                        breakeven_max_foreign_price, currency, breakeven_hint_uk,
                        direct_search_url, link_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        task_id,
                        link.channel,
                        link.route_country,
                        link.reason_status,
                        link.breakeven_max_foreign_price,
                        link.currency,
                        link.breakeven_hint_uk,
                        link.direct_search_url,
                        link.model_dump_json(),
                    ),
                )

        return alerts

    def update_human_decision(
        self,
        offer_id: str,
        decision: str,
        target_price_uah: Optional[float] = None,
        notes: str = "",
    ) -> dict[str, Any]:
        clean_decision = (decision or "PENDING").strip().upper()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO human_decisions (offer_id, decision, target_price_uah, notes, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(offer_id) DO UPDATE SET
                    decision = excluded.decision,
                    target_price_uah = excluded.target_price_uah,
                    notes = excluded.notes,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (offer_id, clean_decision, target_price_uah, notes or ""),
            )
        row = self._conn.execute(
            "SELECT offer_id, decision, target_price_uah, notes, updated_at FROM human_decisions WHERE offer_id = ?",
            (offer_id,),
        ).fetchone()
        return dict(row) if row else {
            "offer_id": offer_id,
            "decision": clean_decision,
            "target_price_uah": target_price_uah,
            "notes": notes or "",
        }

    def get_human_decisions(self, offer_ids: Optional[list[str]] = None) -> dict[str, dict[str, Any]]:
        if offer_ids is not None:
            if not offer_ids:
                return {}
            placeholders = ",".join("?" for _ in offer_ids)
            rows = self._conn.execute(
                f"SELECT offer_id, decision, target_price_uah, notes, updated_at FROM human_decisions WHERE offer_id IN ({placeholders})",
                offer_ids,
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT offer_id, decision, target_price_uah, notes, updated_at FROM human_decisions"
            ).fetchall()
        return {r["offer_id"]: dict(r) for r in rows}

    def get_task_bundle(self, task_id: str) -> dict[str, Any]:
        task = self.get_task(task_id)
        task_dict = task.model_dump(mode="json") if task else None

        offer_rows = self._conn.execute(
            """
            SELECT offer_json FROM offers_current
            WHERE task_id = ?
            ORDER BY topsis_score DESC, realistic_landed_uah ASC
            """,
            (task_id,),
        ).fetchall()
        offers = [json.loads(r["offer_json"]) for r in offer_rows]

        decisions = self.get_human_decisions([o["offer_id"] for o in offers])
        for o in offers:
            dec = decisions.get(o["offer_id"])
            o["human_decision"] = dec["decision"] if dec else "PENDING"
            o["human_target_price_uah"] = dec["target_price_uah"] if dec else None
            o["human_notes"] = dec["notes"] if dec else ""

        audit_row = self._conn.execute(
            "SELECT audit_json, top_chart_json, updated_at FROM funnel_audits WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        audit_dict = json.loads(audit_row["audit_json"]) if audit_row else {}
        top_chart_dict = json.loads(audit_row["top_chart_json"]) if audit_row else {}

        # Merge human decisions into quartet slots as well
        quartet = top_chart_dict.get("quartet") or {}
        for slot_key, slot_offer in list(quartet.items()):
            if isinstance(slot_offer, dict) and slot_offer.get("offer_id"):
                dec = decisions.get(slot_offer["offer_id"])
                slot_offer["human_decision"] = dec["decision"] if dec else "PENDING"
                slot_offer["human_target_price_uah"] = dec["target_price_uah"] if dec else None
                slot_offer["human_notes"] = dec["notes"] if dec else ""

        link_rows = self._conn.execute(
            "SELECT link_json FROM manual_check_links WHERE task_id = ? ORDER BY id ASC",
            (task_id,),
        ).fetchall()
        manual_links = [json.loads(r["link_json"]) for r in link_rows]

        hist_rows = self._conn.execute(
            """
            SELECT offer_id, channel, realistic_landed_uah, price_raw, currency, recorded_at
            FROM price_history_snapshots
            WHERE task_id = ?
            ORDER BY id DESC
            LIMIT 200
            """,
            (task_id,),
        ).fetchall()
        price_history = [dict(r) for r in hist_rows]

        ranked_offers = [
            o for o in offers
            if o.get("deal_badge") not in ("QUARANTINE_LOW_TRUST", "PRUNED_OUTLIER")
        ]
        human_review_deals = [
            o for o in offers
            if o.get("deal_badge") == "HUMAN_REVIEW_DEAL"
        ]

        cp_rows = self._conn.execute(
            """
            SELECT canonical_id, task_id, brand, mpn, category, display_name,
                   primary_image_url, local_image_path, min_landed_uah, offers_count,
                   channels_json, specs_json, updated_at
            FROM canonical_products
            WHERE task_id = ?
            ORDER BY COALESCE(min_landed_uah, 999999999) ASC
            """,
            (task_id,),
        ).fetchall()
        canonical_products = [
            {
                "canonical_id": r["canonical_id"],
                "task_id": r["task_id"],
                "brand": r["brand"],
                "mpn": r["mpn"],
                "category": r["category"],
                "display_name": r["display_name"],
                "primary_image_url": r["primary_image_url"],
                "local_image_path": r["local_image_path"],
                "min_landed_uah": r["min_landed_uah"],
                "offers_count": r["offers_count"],
                "channels": json.loads(r["channels_json"] or "[]"),
                "specs": json.loads(r["specs_json"] or "{}"),
                "updated_at": r["updated_at"],
            }
            for r in cp_rows
        ]

        return {
            "task_id": task_id,
            "task": task_dict,
            "canonical_products": canonical_products,
            "offers": offers,
            "ranked_offers": ranked_offers,
            "human_review_deals": human_review_deals,
            "quarantine_offers": audit_dict.get("quarantine_offers", []),
            "pruned_offers": audit_dict.get("pruned_offers", []),
            "manual_links": manual_links,
            "audit": audit_dict,
            "top_chart": top_chart_dict,
            "human_decisions": decisions,
            "price_history": price_history,
            "updated_at": audit_row["updated_at"] if audit_row else None,
        }

    def upsert_canonical_products(self, task_id: str, products: list[Any]) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM canonical_products WHERE task_id = ?", (task_id,))
            for p in products:
                pd = _model_to_dict(p)
                self._conn.execute(
                    """
                    INSERT INTO canonical_products (
                        canonical_id, task_id, brand, mpn, category, display_name,
                        primary_image_url, local_image_path, min_landed_uah, offers_count,
                        channels_json, specs_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(canonical_id) DO UPDATE SET
                        task_id = excluded.task_id,
                        brand = excluded.brand,
                        mpn = excluded.mpn,
                        category = excluded.category,
                        display_name = excluded.display_name,
                        primary_image_url = CASE
                            WHEN excluded.primary_image_url != '' THEN excluded.primary_image_url
                            ELSE canonical_products.primary_image_url
                        END,
                        min_landed_uah = excluded.min_landed_uah,
                        offers_count = excluded.offers_count,
                        channels_json = excluded.channels_json,
                        specs_json = excluded.specs_json,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        pd["canonical_id"],
                        task_id or pd.get("task_id", ""),
                        pd.get("brand", ""),
                        pd.get("mpn", ""),
                        pd.get("category", "general"),
                        pd.get("display_name", pd["canonical_id"]),
                        pd.get("primary_image_url", ""),
                        pd.get("local_image_path", ""),
                        pd.get("min_landed_uah"),
                        int(pd.get("offers_count") or 0),
                        json.dumps(pd.get("channels") or [], ensure_ascii=False),
                        json.dumps(pd.get("specs") or {}, ensure_ascii=False),
                    ),
                )

    def record_channel_metric(
        self,
        *,
        task_id: str,
        channel: str,
        status_code: int = 200,
        offers_raw: int = 0,
        offers_valid: int = 0,
        antibot_hit: bool = False,
        elapsed_ms: int = 0,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO harvest_run_metrics (
                    task_id, channel, status_code, offers_raw, offers_valid, antibot_hit, elapsed_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, channel.lower(), int(status_code), int(offers_raw), int(offers_valid), 1 if antibot_hit else 0, int(elapsed_ms)),
            )

    def get_channel_health(self, lookback: int = 3) -> dict[str, dict[str, Any]]:
        channels = [
            r["channel"]
            for r in self._conn.execute("SELECT DISTINCT channel FROM harvest_run_metrics").fetchall()
        ]
        health: dict[str, dict[str, Any]] = {}
        for ch in channels:
            rows = self._conn.execute(
                """
                SELECT status_code, offers_raw, offers_valid, antibot_hit, elapsed_ms, recorded_at
                FROM harvest_run_metrics
                WHERE channel = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (ch, lookback),
            ).fetchall()
            consecutive_empty_200 = (
                len(rows) >= lookback
                and all(r["status_code"] == 200 and r["offers_raw"] == 0 and r["antibot_hit"] == 0 for r in rows)
            )
            antibot_hits = sum(1 for r in rows if r["antibot_hit"])
            if consecutive_empty_200:
                status = "SELECTOR_DRIFT"
            elif antibot_hits == len(rows) and rows:
                status = "ANTIBOT_BLOCKED"
            else:
                status = "HEALTHY"
            health[ch] = {
                "status": status,
                "recent_runs": len(rows),
                "last_offers_raw": rows[0]["offers_raw"] if rows else 0,
                "antibot_hits": antibot_hits,
            }
        return health

    def upsert_embedding(
        self,
        *,
        entity_type: str,
        entity_id: str,
        vector: list[float],
        space: str = "text",
        model: str = "local-ngram-hash-256",
        text_hash: str = "",
    ) -> None:
        from omni_agent.core.vectorizer import pack_vector

        if not vector:
            return
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO entity_embeddings (
                    entity_type, entity_id, space, model, dim, text_hash, vector_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(entity_type, entity_id, space) DO UPDATE SET
                    model = excluded.model,
                    dim = excluded.dim,
                    text_hash = excluded.text_hash,
                    vector_blob = excluded.vector_blob,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (entity_type, entity_id, space, model, len(vector), text_hash, pack_vector(vector)),
            )

    def get_embedding(
        self,
        *,
        entity_type: str,
        entity_id: str,
        space: str = "text",
    ) -> Optional[dict[str, Any]]:
        from omni_agent.core.vectorizer import unpack_vector

        row = self._conn.execute(
            """
            SELECT entity_type, entity_id, space, model, dim, text_hash, vector_blob, updated_at
            FROM entity_embeddings
            WHERE entity_type = ? AND entity_id = ? AND space = ?
            """,
            (entity_type, entity_id, space),
        ).fetchone()
        if not row:
            return None
        return {
            "entity_type": row["entity_type"],
            "entity_id": row["entity_id"],
            "space": row["space"],
            "model": row["model"],
            "dim": row["dim"],
            "text_hash": row["text_hash"],
            "vector": unpack_vector(row["vector_blob"]),
            "updated_at": row["updated_at"],
        }

    def find_nearest_embeddings(
        self,
        query_vector: list[float],
        *,
        entity_type: str,
        space: str = "text",
        top_k: int = 5,
        exclude_entity_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        from omni_agent.core.vectorizer import cosine_similarity, unpack_vector

        if not query_vector:
            return []
        rows = self._conn.execute(
            """
            SELECT entity_id, model, dim, vector_blob
            FROM entity_embeddings
            WHERE entity_type = ? AND space = ? AND dim = ?
            """,
            (entity_type, space, len(query_vector)),
        ).fetchall()
        scored: list[dict[str, Any]] = []
        for r in rows:
            eid = r["entity_id"]
            if exclude_entity_id and eid == exclude_entity_id:
                continue
            vec = unpack_vector(r["vector_blob"])
            sim = round(cosine_similarity(query_vector, vec), 4)
            scored.append({"entity_id": eid, "similarity": sim, "model": r["model"]})
        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return scored[:top_k]

    def get_user_preference_vector(self, space: str = "text") -> list[float]:
        from omni_agent.core.vectorizer import compute_preference_vector, unpack_vector

        rows = self._conn.execute(
            """
            SELECT hd.decision, ee.vector_blob
            FROM human_decisions hd
            JOIN entity_embeddings ee
              ON ee.entity_type = 'offer' AND ee.entity_id = hd.offer_id AND ee.space = ?
            """,
            (space,),
        ).fetchall()
        approved: list[list[float]] = []
        rejected: list[list[float]] = []
        for r in rows:
            dec = str(r["decision"] or "").upper()
            vec = unpack_vector(r["vector_blob"])
            if not vec:
                continue
            if dec in ("APPROVE", "APPROVED", "WATCH", "BOUGHT", "КУПЛЕНО"):
                approved.append(vec)
            elif dec in ("REJECT", "REJECTED"):
                rejected.append(vec)
        return compute_preference_vector(approved, rejected)

    # ------------------------------------------------------------------
    # Sprint 24: Online Preference Feedback & Deal Alert Deduplication
    # ------------------------------------------------------------------
    def record_preference_feedback(
        self,
        *,
        offer_id: str,
        action: str,
        task_id: str = "",
        category: str = "general",
        channel: str = "",
        title: str = "",
        brand: str = "",
        price_uah: Optional[float] = None,
        tokens: Optional[list[str]] = None,
        notes: str = "",
    ) -> int:
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO user_preference_feedback (
                    offer_id, task_id, category, channel, action,
                    title, brand, price_uah, tokens_json, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(offer_id or ""),
                    str(task_id or ""),
                    str(category or "general").lower(),
                    str(channel or "").lower(),
                    str(action or "").lower(),
                    str(title or ""),
                    str(brand or ""),
                    float(price_uah) if price_uah is not None else None,
                    json.dumps(list(tokens or []), ensure_ascii=False),
                    str(notes or ""),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_preference_feedback(
        self,
        *,
        category: Optional[str] = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        if category:
            rows = self._conn.execute(
                """
                SELECT * FROM user_preference_feedback
                WHERE category = ?
                ORDER BY id DESC LIMIT ?
                """,
                (category.strip().lower(), int(limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM user_preference_feedback ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["tokens"] = json.loads(d.get("tokens_json") or "[]")
            except Exception:
                d["tokens"] = []
            out.append(d)
        return out

    def clear_preference_feedback(self, category: Optional[str] = None) -> int:
        with self._conn:
            if category:
                cur = self._conn.execute(
                    "DELETE FROM user_preference_feedback WHERE category = ?",
                    (category.strip().lower(),),
                )
            else:
                cur = self._conn.execute("DELETE FROM user_preference_feedback")
            return int(cur.rowcount or 0)

    def has_deal_alert_been_sent(self, alert_key: str, *, ttl_hours: int = 72) -> bool:
        row = self._conn.execute(
            """
            SELECT 1 FROM sent_deal_alerts
            WHERE alert_key = ?
              AND sent_at >= datetime('now', ?)
            """,
            (str(alert_key), f"-{int(max(1, ttl_hours))} hours"),
        ).fetchone()
        return row is not None

    def mark_deal_alert_sent(
        self,
        *,
        alert_key: str,
        offer_id: str,
        task_id: str = "",
        alert_type: str = "instant",
        discount_pct: Optional[float] = None,
        landed_uah: Optional[float] = None,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO sent_deal_alerts (
                    alert_key, offer_id, task_id, alert_type, discount_pct, landed_uah, sent_at
                ) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(alert_key) DO UPDATE SET
                    discount_pct = excluded.discount_pct,
                    landed_uah = excluded.landed_uah,
                    sent_at = CURRENT_TIMESTAMP
                """,
                (
                    str(alert_key),
                    str(offer_id),
                    str(task_id),
                    str(alert_type),
                    float(discount_pct) if discount_pct is not None else None,
                    float(landed_uah) if landed_uah is not None else None,
                ),
            )
