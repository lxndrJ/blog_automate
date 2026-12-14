# tests/test_smoke.py – Smoke-Tests für reine Funktionen der Pipeline.
#
# Kein Netzwerk, keine LLM-Calls, keine State-File-Mutation: getestet werden
# nur pure Helper (Dedup-Normalisierung, Uhrzeit-Guard, Editor-Parser,
# YAML/Filename-Helper, Qualitäts-Gate, Slot-Wahl, Lizenz-Allowlist, Retry).
#
# Ausführen:  python -m pytest tests/ -v
import re
import sys
from pathlib import Path

import pytest

# Repo-Root auf sys.path (Tests laufen auch ohne installiertes Paket)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import daily_publisher as dp
import image
import orchestrator
import publisher
import retry
import titles
from agents import editor
from topic_generator import _is_time_anchored


# ── Titel-Normalisierung (Dedup) ────────────────────────────────────────────

class TestNormalize:
    def test_umlauts_werden_zerlegt(self):
        assert titles._normalize("Über die Brücke") == "uber die brucke"

    def test_ampersand_wird_und(self):
        assert titles._normalize("Salt & Pepper") == "salt und pepper"

    def test_case_und_whitespace(self):
        assert titles._normalize("  MARSEILLE ") == "marseille"

    def test_satzzeichen_fliegen_raus(self):
        assert titles._normalize("Valletta: Nachts!") == "valletta nachts"

    def test_scharfes_s_bleibt(self):
        # Bekanntes Verhalten (Review F14): ß wird von NFD NICHT zu "ss".
        # Der Test dokumentiert den Ist-Zustand, damit Änderungen auffallen.
        assert titles._normalize("Straße") == "straße"
        assert titles._normalize("Straße") != titles._normalize("Strasse")

    def test_dedup_ueber_normalisierung(self):
        # Gleiche Titel in verschiedener Schreibweise müssen kollidieren
        norm_a = titles._normalize("Kaffee & Kuchen in München")
        norm_b = titles._normalize("kaffee und kuchen in munchen")
        assert norm_a == norm_b


# ── Uhrzeit-Guard (bekannter LLM-Bias) ──────────────────────────────────────

class TestTimeAnchorGuard:
    @pytest.mark.parametrize("topic", [
        "Die 9:07-Pause am Gleis",
        "Kaffee um 16:00 Uhr",
        "Tee um 16 Uhr",
        "Morgenroutine um 6.30",
    ])
    def test_uhrzeit_erkannt(self, topic):
        assert _is_time_anchored(topic) is True

    @pytest.mark.parametrize("topic", [
        "Sieben Minuten Ruhe am Morgen",
        "Der Markt von Surquillo",
        "Nachtzug nach Lissabon",
    ])
    def test_ohne_uhrzeit_ok(self, topic):
        assert _is_time_anchored(topic) is False


# ── Editor-Parser ───────────────────────────────────────────────────────────

class TestEditorParse:
    def test_gueltiges_format(self):
        revised = "x" * 250
        text = f"=== EDIT NOTES ===\n- Hinweis eins\n- Hinweis zwei\n=== REVISED MARKDOWN ===\n{revised}"
        final, notes = editor._parse(text, fallback="FALLBACK")
        assert final == revised
        assert notes == ["Hinweis eins", "Hinweis zwei"]

    def test_formatfehler_faellt_auf_draft_zurueck(self):
        final, notes = editor._parse("Antwort ohne Markup", fallback="DRAFT")
        assert final == "DRAFT"
        assert notes[0].startswith("Editor:")

    def test_zu_kurze_revision_faellt_zurueck(self):
        text = "=== EDIT NOTES ===\n- x\n=== REVISED MARKDOWN ===\nkurz"
        final, notes = editor._parse(text, fallback="DRAFT")
        assert final == "DRAFT"
        assert notes[0].startswith("Editor:")

    def test_leere_notes_liste(self):
        text = "=== EDIT NOTES ===\n(nichts)\n=== REVISED MARKDOWN ===\n" + "y" * 250
        final, notes = editor._parse(text, fallback="FALLBACK")
        assert final == "y" * 250
        assert notes == ["(keine Hinweise)"]


# ── Publisher-Helper ────────────────────────────────────────────────────────

class TestPublisherHelpers:
    def test_yaml_escape_quotes(self):
        assert publisher._yaml_escape('Titel "mit" Quotes') == 'Titel \\"mit\\" Quotes'

    def test_yaml_escape_newlines(self):
        assert publisher._yaml_escape("a\nb\r") == "a b"

    def test_safe_filename(self):
        assert publisher._safe_filename("Salt & Pepper: A Story!") == "salt-und-pepper-a-story"

    def test_link_limit_unverändert_bei_wenig_links(self):
        body = "Text mit [einem Link](https://example.com) Ende."
        assert publisher._enforce_link_limit(body, max_links=5) == body

    def test_link_limit_kappt_ueberschuss(self):
        body = "\n".join(
            f"- [Quelle {i}](https://example.com/{i})" for i in range(7)
        )
        out = publisher._enforce_link_limit(body, max_links=5)
        urls = re.findall(r"https?://[^\s)]+", out)
        assert len(urls) == 5
        assert "https://example.com/0" in out   # erste bleiben
        assert "https://example.com/4" in out
        assert "https://example.com/6" not in out  # überschüssige weg


# ── Qualitäts-Gate (orchestrator) ───────────────────────────────────────────

class TestQualityGate:
    def test_guter_post_passiert(self):
        final = " ".join(["Wort"] * 400)
        assert orchestrator._quality_problems(final, ["https://quelle"]) == []

    def test_zu_kurz_blockiert(self):
        problems = orchestrator._quality_problems(" ".join(["Wort"] * 100),
                                                  ["https://quelle"])
        assert len(problems) == 1
        assert "Wörter" in problems[0]

    def test_leerer_body_blockiert(self):
        problems = orchestrator._quality_problems("", [])
        assert len(problems) == 2  # Wörter + Quellen

    def test_quellenlos_blockiert(self):
        final = " ".join(["Wort"] * 400)
        problems = orchestrator._quality_problems(final, [])
        assert len(problems) == 1
        assert "Quellen" in problems[0]

    def test_editor_fallback_erkannt(self):
        assert orchestrator._editor_fell_back(
            ["Editor: erwartetes Format nicht gefunden – Entwurf unverändert übernommen"]
        )
        assert not orchestrator._editor_fell_back(["(keine Hinweise)", "Stil gestrafft"])


# ── Wochenplan-Slot-Wahl (daily_publisher) ─────────────────────────────────

class TestWeeklyPlan:
    def test_wochenlabel_format(self):
        assert re.fullmatch(r"\d{4}-W(0[1-9]|[1-4]\d|5[0-3])",
                            dp.current_week_label())

    def test_slot_wahl_ueber_wochentag(self):
        plan = {"week": "2026-W51",
                "slots": [{"day": d, "topic": f"T{d}"} for d in range(1, 8)]}
        assert dp.today_slot(plan, day_override=3)["topic"] == "T3"

    def test_slot_wahl_nach_published_flag(self):
        plan = {"week": "2026-W51",
                "slots": [{"day": 1, "published": True}, {"day": 2}]}
        assert dp._is_published(dp.today_slot(plan, day_override=1))
        assert not dp._is_published(dp.today_slot(plan, day_override=2))

    def test_fehlender_slot_wirft(self):
        plan = {"week": "2026-W51", "slots": [{"day": 1}]}
        with pytest.raises(ValueError):
            dp.today_slot(plan, day_override=5)


# ── Lizenz-Allowlist (image.py) ─────────────────────────────────────────────

class TestLicenseAllowlist:
    @pytest.mark.parametrize("lic", [
        "CC BY 4.0", "CC BY 3.0", "CC BY-SA 4.0", "CC0 1.0",
        "CC0", "Public Domain", "CC BY 2.0 DE",
    ])
    def test_freie_lizenzen_ok(self, lic):
        assert image._license_ok(lic) is True

    @pytest.mark.parametrize("lic", [
        "CC BY-NC 4.0",          # nicht-kommerziell
        "CC BY-ND 2.0",          # keine Bearbeitungen
        "CC BY-NC-SA 4.0",       # NC + SA
        "CC BY-SA-NC 4.0",       # NC in anderer Position
        "GFDL",                  # unklar/frei, aber nicht allowlistet
        "Copyrighted free use", # keine klare freie Lizenz
        "",                      # fehlende Angabe
    ])
    def test_nicht_freie_lizenzen_blockiert(self, lic):
        assert image._license_ok(lic) is False


# ── Retry-Helper (ohne Netzwerk) ────────────────────────────────────────────

class TestRetryHelper:
    def test_retrybare_status(self):
        assert 429 in retry.RETRYABLE_STATUS
        assert 503 in retry.RETRYABLE_STATUS
        assert 400 not in retry.RETRYABLE_STATUS  # Bad Request: sofort fail
        assert 401 not in retry.RETRYABLE_STATUS  # Auth: sofort fail

    def test_retry_after_header_wird_beachtet(self):
        import requests
        resp = requests.Response()
        resp.headers["Retry-After"] = "7"
        assert retry._wait_time(resp, 2.0, 30.0) == 7.0

    def test_retry_after_deckel(self):
        import requests
        resp = requests.Response()
        resp.headers["Retry-After"] = "999"
        assert retry._wait_time(resp, 2.0, 30.0) == 30.0

    def test_backoff_mit_jitter(self):
        wait = retry._wait_time(None, 2.0, 30.0)
        assert 2.0 <= wait <= 3.0  # Backoff + Jitter ≤ 1s
