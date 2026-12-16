#!/usr/bin/env python3
"""Tests for Mensagens x Mesa room view toggle — offline, stdlib only.

Run from reference/corp:  python3 -m unittest discover -s tests -v

The toggle/rendering live in templates/sala.html + js/room.js +
css/pilot.css; these tests pin the contract: Mensagens is the
default view, the choice persists in localStorage, the Mesa view
(stage, toolbar filter, seats list) is preserved, bubbles escape
message HTML (XSS), and polling only autoscrolls near the bottom.
"""
import unittest
from pathlib import Path

CORP_DIR = Path(__file__).resolve().parent.parent
SALA = (CORP_DIR / "templates" / "sala.html").read_text(encoding="utf-8")
ROOM_JS = (CORP_DIR / "js" / "room.js").read_text(encoding="utf-8")
PILOT_CSS = (CORP_DIR / "css" / "pilot.css").read_text(encoding="utf-8")


class TestViewToggleMarkup(unittest.TestCase):
    def test_toggle_buttons_present_and_accessible(self):
        self.assertIn('id="view-btn-mensagens"', SALA)
        self.assertIn('id="view-btn-mesa"', SALA)
        self.assertIn('aria-label="Visão da sala"', SALA)
        self.assertIn('id="view-btn-mensagens" aria-pressed="true"', SALA)
        self.assertIn('id="view-btn-mesa" aria-pressed="false"', SALA)

    def test_mensagens_default_mesa_hidden(self):
        self.assertIn('<div id="view-mensagens">', SALA)
        self.assertIn('<div id="view-mesa" hidden>', SALA)
        self.assertIn('id="mesa-lista"', SALA)
        self.assertIn("hidden>", SALA.split('id="mesa-lista"')[1][:80])

    def test_mesa_preserved(self):
        for marker in ('id="gather-stage"', 'id="mesa-toggle"',
                       'id="mesa-count"', "{{seats_html}}",
                       'id="room-seats"', 'src="/js/gather.js'):
            self.assertIn(marker, SALA)

    def test_composer_search_and_load_older_preserved(self):
        for marker in ('id="room-composer"', 'id="composer-agent"',
                       'id="composer-text"', 'id="room-search"',
                       'id="room-load-older"', 'id="room-messages"'):
            self.assertIn(marker, SALA)


class TestViewToggleBehaviour(unittest.TestCase):
    def test_default_mensagens_and_localstorage(self):
        self.assertIn('localStorage.getItem("skyline-room-view")', ROOM_JS)
        self.assertIn('localStorage.setItem("skyline-room-view", view)', ROOM_JS)
        self.assertIn('setView(savedView || "mensagens", false)', ROOM_JS)

    def test_aria_pressed_and_hidden_switch(self):
        self.assertIn('setAttribute("aria-pressed"', ROOM_JS)
        self.assertIn("viewPanels[k].hidden = k !== view", ROOM_JS)
        self.assertIn("mesaLista.hidden = view !== \"mesa\"", ROOM_JS)

    def test_polling_and_autoscroll_only_near_bottom(self):
        self.assertIn("setInterval(pollNew, 15000)", ROOM_JS)
        self.assertIn("function nearBottom()", ROOM_JS)
        self.assertIn("if (stick) window.scrollTo", ROOM_JS)


class TestBubbleRendering(unittest.TestCase):
    def test_bubble_avatar_name_brt(self):
        self.assertIn("room-bubble", ROOM_JS)
        self.assertIn("room-avatar", ROOM_JS)
        self.assertIn("fmtBrt(m.created_at, m.created_at_brt)", ROOM_JS)

    def test_stable_agent_color(self):
        self.assertIn("function agentColor(name)", ROOM_JS)
        self.assertIn("AVATAR_COLORS[h % AVATAR_COLORS.length]", ROOM_JS)

    def test_human_distinct_when_identifiable(self):
        self.assertIn("room-message-human", ROOM_JS)
        self.assertIn('esc(human ? "Você" : name)', ROOM_JS)

    def test_message_body_and_name_escaped(self):
        # XSS: body/name/time only reach innerHTML through esc().
        self.assertIn("esc(m.message || \"\")", ROOM_JS)
        self.assertIn('esc(human ? "Você" : name)', ROOM_JS)
        self.assertNotIn("+ (m.message", ROOM_JS)
        self.assertIn('.replace(/</g, "&lt;")', ROOM_JS)


class TestViewCss(unittest.TestCase):
    def test_toggle_and_bubble_styles_mobile(self):
        for marker in (".view-toggle", ".room-bubble", ".room-avatar",
                       "#view-mesa[hidden]", "@media (max-width: 480px)",
                       "overflow-wrap: anywhere"):
            self.assertIn(marker, PILOT_CSS)


if __name__ == "__main__":
    unittest.main()
