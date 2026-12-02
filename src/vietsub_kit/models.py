from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class BBoxPt:
    x: float
    y: float
    width: float
    height: float

    @property
    def x1(self) -> float:
        return self.x + self.width

    @property
    def y1(self) -> float:
        return self.y + self.height

    def to_rect_tuple(self) -> tuple[float, float, float, float]:
        return (self.x, self.y, self.x1, self.y1)

    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    def intersects(self, other: BBoxPt, padding: float = 0.0) -> bool:
        return not (
            self.x1 + padding <= other.x
            or other.x1 + padding <= self.x
            or self.y1 + padding <= other.y
            or other.y1 + padding <= self.y
        )

    def contains(self, other: BBoxPt, tolerance: float = 2.0) -> bool:
        return (
            other.x >= self.x - tolerance
            and other.y >= self.y - tolerance
            and other.x1 <= self.x1 + tolerance
            and other.y1 <= self.y1 + tolerance
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BBoxPt:
        return cls(
            x=round(float(data["x"]), 2),
            y=round(float(data["y"]), 2),
            width=round(float(data["width"]), 2),
            height=round(float(data["height"]), 2),
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "x": round(self.x, 2),
            "y": round(self.y, 2),
            "width": round(self.width, 2),
            "height": round(self.height, 2),
        }


@dataclass
class InlineIconRef:
    token: str
    asset_rel_path: str
    width_pt: float
    height_pt: float
    orig_bbox_pt: BBoxPt

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InlineIconRef:
        return cls(
            token=str(data["token"]),
            asset_rel_path=str(data["asset_rel_path"]),
            width_pt=float(data["width_pt"]),
            height_pt=float(data["height_pt"]),
            orig_bbox_pt=BBoxPt.from_dict(data["orig_bbox_pt"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "asset_rel_path": self.asset_rel_path,
            "width_pt": round(self.width_pt, 2),
            "height_pt": round(self.height_pt, 2),
            "orig_bbox_pt": self.orig_bbox_pt.to_dict(),
        }


@dataclass
class TextBlockRecord:
    block_id: str
    str_id: str
    page_number: int
    category: str
    source_text: str
    bbox_pt: BBoxPt
    font_name: str = "Helvetica"
    font_size_pt: float = 10.0
    color_hex: str = "#1A1A1A"
    is_bold: bool = False
    is_italic: bool = False
    is_serif: bool = False
    alignment: str = "left"
    rotation_deg: float = 0.0
    needs_stroke_halo: bool = False
    stroke_color_hex: str = "#000000"
    inline_icons: list[InlineIconRef] = field(default_factory=list)
    auto_locked: bool = False
    locked_translation: str = ""
    flow_bands: list[BBoxPt] = field(default_factory=list)
    orig_line_rects: list[BBoxPt] = field(default_factory=list)
    toc_structure: dict[str, Any] | None = None
    line_pitch_pt: float = 0.0
    optical_font_size_pt: float = 0.0
    section_path: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TextBlockRecord:
        raw_toc = data.get("toc_structure")
        toc_val = dict(raw_toc) if isinstance(raw_toc, dict) else None
        return cls(
            block_id=str(data["block_id"]),
            str_id=str(data["str_id"]),
            page_number=int(data["page_number"]),
            category=str(data["category"]),
            source_text=str(data["source_text"]),
            bbox_pt=BBoxPt.from_dict(data["bbox_pt"]),
            font_name=str(data.get("font_name", "Helvetica")),
            font_size_pt=float(data.get("font_size_pt", 10.0)),
            color_hex=str(data.get("color_hex", "#1A1A1A")),
            is_bold=bool(data.get("is_bold", False)),
            is_italic=bool(data.get("is_italic", False)),
            is_serif=bool(data.get("is_serif", False)),
            alignment=str(data.get("alignment", "left")),
            rotation_deg=float(data.get("rotation_deg", 0.0)),
            needs_stroke_halo=bool(data.get("needs_stroke_halo", False)),
            stroke_color_hex=str(data.get("stroke_color_hex", "#000000")),
            inline_icons=[InlineIconRef.from_dict(item) for item in data.get("inline_icons", [])],
            auto_locked=bool(data.get("auto_locked", False)),
            locked_translation=str(data.get("locked_translation", "")),
            flow_bands=[BBoxPt.from_dict(b) for b in data.get("flow_bands", [])],
            orig_line_rects=[BBoxPt.from_dict(b) for b in data.get("orig_line_rects", [])],
            toc_structure=toc_val,
            line_pitch_pt=round(float(data.get("line_pitch_pt", 0.0) or 0.0), 2),
            optical_font_size_pt=round(float(data.get("optical_font_size_pt", 0.0) or 0.0), 2),
            section_path=str(data.get("section_path", "") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["bbox_pt"] = self.bbox_pt.to_dict()
        payload["inline_icons"] = [icon.to_dict() for icon in self.inline_icons]
        payload["flow_bands"] = [b.to_dict() for b in self.flow_bands]
        payload["orig_line_rects"] = [b.to_dict() for b in self.orig_line_rects]
        payload["line_pitch_pt"] = round(float(self.line_pitch_pt), 2)
        payload["optical_font_size_pt"] = round(float(self.optical_font_size_pt), 2)
        if self.toc_structure is None:
            payload.pop("toc_structure", None)
        if not self.section_path:
            payload.pop("section_path", None)
        return payload


@dataclass
class PageInfo:
    page_number: int
    width_pt: float
    height_pt: float
    rotation: int = 0
    page_kind: str = "VECTOR"
    is_spread: bool = False
    protected_mockup_zones: list[BBoxPt] = field(default_factory=list)
    graphic_obstacles: list[BBoxPt] = field(default_factory=list)
    border_segments: list[BBoxPt] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageInfo:
        return cls(
            page_number=int(data["page_number"]),
            width_pt=float(data["width_pt"]),
            height_pt=float(data["height_pt"]),
            rotation=int(data.get("rotation", 0)),
            page_kind=str(data.get("page_kind", "VECTOR")),
            is_spread=bool(data.get("is_spread", False)),
            protected_mockup_zones=[
                BBoxPt.from_dict(z) for z in data.get("protected_mockup_zones", [])
            ],
            graphic_obstacles=[
                BBoxPt.from_dict(z) for z in data.get("graphic_obstacles", [])
            ],
            border_segments=[
                BBoxPt.from_dict(z) for z in data.get("border_segments", [])
            ],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "width_pt": round(self.width_pt, 2),
            "height_pt": round(self.height_pt, 2),
            "rotation": self.rotation,
            "page_kind": self.page_kind,
            "is_spread": self.is_spread,
            "protected_mockup_zones": [z.to_dict() for z in self.protected_mockup_zones],
            "graphic_obstacles": [z.to_dict() for z in self.graphic_obstacles],
            "border_segments": [z.to_dict() for z in self.border_segments],
        }


VALID_GLOSSARY_POLICIES = {
    "KEEP_ORIGINAL",
    "COMPONENT_LABEL",
    "BILINGUAL_ANCHOR",
    "CONTEXTUAL_VI",
    "TRANSLATE_VI",
}


@dataclass
class GlossaryTerm:
    source_term: str
    target_vi: str
    policy: str = "TRANSLATE_VI"
    category: str = "Mechanic"
    component_type: str = ""
    context_note: str = ""

    def __post_init__(self) -> None:
        if self.policy not in VALID_GLOSSARY_POLICIES:
            raise ValueError(
                f"Invalid glossary policy '{self.policy}'. Expected one of {sorted(VALID_GLOSSARY_POLICIES)}"
            )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GlossaryTerm:
        raw_policy = str(data.get("policy", "TRANSLATE_VI")).strip()
        policy_map = {
            "Preserve English": "KEEP_ORIGINAL",
            "KEEP_ORIGINAL": "KEEP_ORIGINAL",
            "COMPONENT_LABEL": "COMPONENT_LABEL",
            "BILINGUAL_ANCHOR": "BILINGUAL_ANCHOR",
            "CONTEXTUAL_VI": "CONTEXTUAL_VI",
            "Translate": "TRANSLATE_VI",
            "TRANSLATE_VI": "TRANSLATE_VI",
        }
        norm_policy = policy_map.get(raw_policy, raw_policy)
        return cls(
            source_term=str(data.get("source_term") or data.get("original_term") or "").strip(),
            target_vi=str(data.get("target_vi") or data.get("vietnamese_translation") or "").strip(),
            policy=norm_policy,
            category=str(data.get("category", "Mechanic")).strip(),
            component_type=str(data.get("component_type", "") or "").strip(),
            context_note=str(data.get("context_note", "") or "").strip(),
        )

    def to_dict(self) -> dict[str, str]:
        out = {
            "source_term": self.source_term,
            "target_vi": self.target_vi,
            "policy": self.policy,
            "category": self.category,
        }
        if self.component_type:
            out["component_type"] = self.component_type
        if self.context_note:
            out["context_note"] = self.context_note
        return out


@dataclass
class GameContextProfile:
    """Context profile describing the board game's setting, goal, tone, and Approach-A components."""

    game_title: str
    doc_type: str = "Rulebook"
    theme_and_setting: str = ""
    player_role_and_goal: str = ""
    tone_style: str = ""
    component_overview: str = ""
    physical_printed_components: list[dict[str, str]] = field(default_factory=list)
    icon_only_components: list[dict[str, str]] = field(default_factory=list)
    section_outline: list[str] = field(default_factory=list)
    sample_intro_lines: list[str] = field(default_factory=list)
    confirmed: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GameContextProfile:
        return cls(
            game_title=str(data.get("game_title", "Unknown Game")).strip(),
            doc_type=str(data.get("doc_type", "Rulebook")).strip(),
            theme_and_setting=str(data.get("theme_and_setting", "")).strip(),
            player_role_and_goal=str(data.get("player_role_and_goal", "")).strip(),
            tone_style=str(data.get("tone_style", "")).strip(),
            component_overview=str(data.get("component_overview", "")).strip(),
            physical_printed_components=[
                {str(k): str(v) for k, v in item.items()}
                for item in data.get("physical_printed_components", [])
                if isinstance(item, dict)
            ],
            icon_only_components=[
                {str(k): str(v) for k, v in item.items()}
                for item in data.get("icon_only_components", [])
                if isinstance(item, dict)
            ],
            section_outline=[str(s) for s in data.get("section_outline", []) if str(s).strip()],
            sample_intro_lines=[str(s) for s in data.get("sample_intro_lines", []) if str(s).strip()],
            confirmed=bool(data.get("confirmed", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GlossaryDoc:
    game_title: str
    game_slug: str
    version: str = "1.0"
    physical_card_lock: bool = True
    policy_notes: list[str] = field(default_factory=list)
    terms: list[GlossaryTerm] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GlossaryDoc:
        title = str(data.get("game_title", "Unknown Game")).strip()
        slug = str(data.get("game_slug", "")).strip() or title.lower().replace(" ", "-")
        return cls(
            game_title=title,
            game_slug=slug,
            version=str(data.get("version", "1.0")),
            physical_card_lock=bool(data.get("physical_card_lock", True)),
            policy_notes=[str(n) for n in data.get("policy_notes", [])],
            terms=[GlossaryTerm.from_dict(t) for t in data.get("terms", [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "game_title": self.game_title,
            "game_slug": self.game_slug,
            "version": self.version,
            "physical_card_lock": self.physical_card_lock,
            "policy_notes": self.policy_notes,
            "terms": [t.to_dict() for t in self.terms],
        }


@dataclass
class JobState:
    job_id: str
    input_pdf: str
    output_dir: str
    game_name: str = ""
    doc_type: str = "Rulebook"
    proposed_filename: str = ""
    total_pages: int = 0
    preview_pages: int | None = None
    glossary_locked: bool = False
    completed_batches: list[str] = field(default_factory=list)
    total_batches: int = 0
    rendered_pages: list[int] = field(default_factory=list)
    flagged_visual_pages: list[int] = field(default_factory=list)
    exported_pdf_path: str = ""
    updated_at: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JobState:
        return cls(
            job_id=str(data["job_id"]),
            input_pdf=str(data["input_pdf"]),
            output_dir=str(data["output_dir"]),
            game_name=str(data.get("game_name", "")),
            doc_type=str(data.get("doc_type", "Rulebook")),
            proposed_filename=str(data.get("proposed_filename", "")),
            total_pages=int(data.get("total_pages", 0)),
            preview_pages=int(data["preview_pages"]) if data.get("preview_pages") is not None else None,
            glossary_locked=bool(data.get("glossary_locked", False)),
            completed_batches=[str(b) for b in data.get("completed_batches", [])],
            total_batches=int(data.get("total_batches", 0)),
            rendered_pages=[int(p) for p in data.get("rendered_pages", [])],
            flagged_visual_pages=[int(p) for p in data.get("flagged_visual_pages", [])],
            exported_pdf_path=str(data.get("exported_pdf_path", "")),
            updated_at=str(data.get("updated_at", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
