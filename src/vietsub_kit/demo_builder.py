from __future__ import annotations

from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz


def build_demo_mini_rulebook(dest_pdf: Path) -> Path:
    """Create a 100% original, open-license 2-page Board Game Rulebook PDF exercising:
    - Cover title & subtitle
    - Inline game icons mid-sentence (coin + feather)
    - Protected Card Anatomy Mockup Zone (small card text inside a mockup frame + external callouts)
    - Page 2 Card Appendix with physical card proper names (KEEP_ORIGINAL)
    """
    dest_pdf.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()

    # ---------------- PAGE 1: Cover, Turn Rules with Inline Icons & Card Anatomy ----------------
    p1 = doc.new_page(width=420, height=595)
    # Soft parchment background
    p1.draw_rect(fitz.Rect(0, 0, 420, 595), color=None, fill=(0.97, 0.95, 0.90))
    # Header banner
    p1.draw_rect(fitz.Rect(24, 22, 396, 86), color=(0.18, 0.29, 0.36), fill=(0.18, 0.29, 0.36))

    p1.insert_text((105, 52), "SKYWARD SANCTUARIES", fontsize=18, fontname="helv", color=(1, 1, 1))
    p1.insert_text((152, 73), "Official Game Rulebook", fontsize=10.5, fontname="heit", color=(0.92, 0.86, 0.65))

    p1.insert_text((32, 118), "PLAYER TURN", fontsize=13, fontname="hebo", color=(0.18, 0.29, 0.36))
    p1.insert_text(
        (32, 140),
        "On your turn, you must perform 1 action from the sanctuary board.",
        fontsize=9.5,
        fontname="helv",
        color=(0.12, 0.12, 0.12),
    )

    # Inline icon rule line: "Pay 2 " + [gold coin icon] + " to gain 1 card."
    p1.insert_text((32, 166), "Pay 2", fontsize=9.5, fontname="helv", color=(0.12, 0.12, 0.12))
    coin_rect = fitz.Rect(61, 155, 73, 167)
    p1.draw_oval(coin_rect, color=(0.55, 0.38, 0.05), fill=(0.95, 0.76, 0.18), width=1.0)
    p1.insert_text((77, 166), "to draft 1 Guardian card from the display.", fontsize=9.5, fontname="helv", color=(0.12, 0.12, 0.12))

    p1.insert_text(
        (32, 194),
        "If all 4 display slots show the same habitat, you may refresh the tray first.",
        fontsize=9.5,
        fontname="helv",
        color=(0.12, 0.12, 0.12),
    )

    # Card Anatomy Section
    p1.insert_text((32, 238), "CARD ANATOMY", fontsize=13, fontname="hebo", color=(0.18, 0.29, 0.36))

    # Framed Physical Card Mockup Zone (internal micro-text stays untouched!)
    mockup_rect = fitz.Rect(44, 258, 164, 428)
    p1.draw_rect(mockup_rect, color=(0.25, 0.25, 0.25), fill=(0.99, 0.99, 0.98), width=1.5)
    p1.draw_rect(fitz.Rect(50, 264, 158, 290), color=None, fill=(0.85, 0.91, 0.95))
    p1.insert_text((56, 280), "Crimson Sunbird", fontsize=7.5, fontname="hebo", color=(0.1, 0.1, 0.1))
    p1.insert_text((56, 310), "Cost: 2 Nectar", fontsize=6.8, fontname="helv", color=(0.2, 0.2, 0.2))
    p1.insert_text((56, 395), "WHEN PLAYED: Gain 1 seed.", fontsize=6.5, fontname="helv", color=(0.2, 0.2, 0.2))

    # External callout annotations pointing to the card mockup (these SHOULD be translated!)
    p1.draw_line((166, 277), (196, 277), color=(0.75, 0.2, 0.15), width=1.2)
    p1.insert_text((202, 281), "(1) Card Title & Habitat Banner", fontsize=9.5, fontname="hebo", color=(0.15, 0.15, 0.15))

    p1.draw_line((166, 310), (196, 310), color=(0.75, 0.2, 0.15), width=1.2)
    p1.insert_text((202, 314), "(2) Resource Cost required to play", fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.15))

    p1.draw_line((166, 395), (196, 395), color=(0.75, 0.2, 0.15), width=1.2)
    p1.insert_text((202, 399), "(3) Guardian Ability triggered on play", fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.15))

    # ---------------- PAGE 2: Guardian Card Appendix (Physical Card Name Lock) ----------------
    p2 = doc.new_page(width=420, height=595)
    p2.draw_rect(fitz.Rect(0, 0, 420, 595), color=None, fill=(0.97, 0.95, 0.90))
    p2.insert_text((32, 48), "GUARDIAN CARD APPENDIX", fontsize=14, fontname="hebo", color=(0.18, 0.29, 0.36))
    p2.insert_text(
        (32, 68),
        "Cards are listed alphabetically by their printed English card name for easy lookup.",
        fontsize=9.0,
        fontname="heit",
        color=(0.25, 0.25, 0.25),
    )

    rows = [
        (
            "Azure Starling",
            "WHEN ACTIVATED: Tuck 1 card from your hand behind Azure Starling to gain 2 points.",
        ),
        (
            "Crimson Sunbird",
            "WHEN PLAYED: Gain 1 nectar token from the central supply.",
        ),
        (
            "Golden Pheasant",
            "ROUND END: Each player with at least 2 forest cards gains 1 bonus coin.",
        ),
    ]

    y = 105
    for card_name, clarification in rows:
        p2.draw_line((32, y - 12), (388, y - 12), color=(0.78, 0.74, 0.66), width=0.7)
        p2.insert_text((32, y + 6), card_name, fontsize=10.0, fontname="hebo", color=(0.12, 0.22, 0.30))
        p2.insert_textbox(
            fitz.Rect(150, y - 6, 388, y + 48),
            clarification,
            fontsize=9.2,
            fontname="helv",
            color=(0.12, 0.12, 0.12),
        )
        y += 72

    doc.save(str(dest_pdf), deflate=True)
    doc.close()
    return dest_pdf
