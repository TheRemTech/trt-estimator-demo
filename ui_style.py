"""Shared page chrome for Estimator Takeoff.

The short caption is read from the tree. The lab tree ships ``lab_brand.py``;
live does not, so the caption stays empty there. This module does not name a tree.
"""

from __future__ import annotations

import importlib.util
from contextlib import contextmanager
from pathlib import Path

import streamlit as st

# Gold shell from the 2026-10-05 Superdesign labor screen.
# Paper, sidebar, and button fill live in.streamlit/config.toml.
_ACCENT = "#C4A35A"
_WASH = "#F3E6C8"
_INK = "#1F1A14"
#a primary button that cannot be pressed looks it (greyed), not full gold with only a not-allowed cursor.
_DISABLED_BG = "#E8E1D2"
_DISABLED_BORDER = "#D3CABA"
_DISABLED_INK = "#8A8273"


def tree_caption() -> str:
    """Parenthetical in the lab page title, title-cased. Empty when that module is absent."""
    path = Path(__file__).resolve().parent / "lab_brand.py"
    if not path.is_file():
        return ""
    spec = importlib.util.spec_from_file_location("_et_tree_caption", path)
    if spec is None or spec.loader is None:
        return ""
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    title = str(getattr(mod, "PAGE_TITLE", "") or "")
    if "(" not in title or not title.endswith(")"):
        return ""
    inner = title[title.rfind("(") + 1 : -1].strip()
    if not inner:
        return ""
    return inner[:1].upper() + inner[1:].lower()


def apply() -> None:
    st.html(
        f"""<style>
[data-testid="stMarkdownContainer"] p,
[data-testid="stCaptionContainer"] p,
[data-testid="stHeading"],
[data-testid="stHeading"] h1,
[data-testid="stHeading"] h2,
[data-testid="stHeading"] h3,
button p,
label p {{
  font-family: system-ui, "Segoe UI", sans-serif;
}}
header[data-testid="stHeader"] {{
  border-bottom: none !important;
}}
section[data-testid="stSidebar"] {{
  box-shadow: inset 2px 0 0 {_ACCENT};
}}
.trt-nav-expander [data-testid="stIconMaterial"] {{
  font-size: 0 !important;
  line-height: 0 !important;
  color: transparent !important;
  overflow: hidden;
  width: 20px !important;
  height: 20px !important;
}}
.trt-nav-expander [data-testid="stIconMaterial"] .trt-chevron {{
  display: block;
  width: 20px;
  height: 20px;
}}
section[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{
  color: #5E574C;
}}
section[data-testid="stSidebar"] [data-testid="stRadioOption"] {{
  border-radius: 2px;
  padding: 0.28rem 0.45rem;
  margin: 0.1rem 0;
}}
section[data-testid="stSidebar"] [data-testid="stRadioOption"] > div > div > div:first-child {{
  display: none;
}}
section[data-testid="stSidebar"] [data-testid="stRadioOption"][data-selected="true"] {{
  background: {_WASH};
}}
section[data-testid="stSidebar"] [data-testid="stRadioOption"][data-selected="true"] p {{
  color: {_INK};
  font-weight: 500;
}}
[data-testid="stBaseButton-primary"] {{
  background-color: {_ACCENT} !important;
  border-color: {_ACCENT} !important;
  color: {_INK} !important;
}}
[data-testid="stBaseButton-primary"] p {{
  color: {_INK} !important;
}}
[data-testid="stBaseButton-primary"]:disabled {{
  background-color: {_DISABLED_BG} !important;
  border-color: {_DISABLED_BORDER} !important;
  color: {_DISABLED_INK} !important;
  cursor: not-allowed;
}}
[data-testid="stBaseButton-primary"]:disabled p {{
  color: {_DISABLED_INK} !important;
}}
.et-page-rule {{
  height: 2px;
  background: {_ACCENT};
  opacity: 0.72;
  margin: 0.35rem 0 0.85rem 0;
}}
.et-section-label {{
  font-weight: 600;
  font-size: 0.95rem;
  line-height: 1.3;
  color: {_INK};
  margin: 0.7rem 0 0.2rem 0;
}}
[class*="st-key-jobs_chip_"] {{
  border-color: #C9C0B0 !important;
  box-shadow: 0 1px 2px rgba(31, 26, 20, 0.06);
}}
.et-nowrap {{
  white-space: nowrap;
}}
[data-testid="stButton"] button p,
[data-testid="stLinkButton"] a p,
[data-testid="stLinkButton"] p {{
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}}
[class*="st-key-onsite_"] button {{
  min-height: 3.25rem;
}}
.trt-line-cards {{
  display: none;
}}
.trt-line-card {{
  border: 1px solid #E3DCD0;
  border-radius: 6px;
  background: #fff;
  padding: 10px 12px;
  margin: 0 0 8px 0;
}}
.trt-line-card p {{
  margin: 0 0 4px 0;
}}
@media (max-width: 480px) {{
  [data-testid="stMain"] [data-testid="stButton"] button,
  [data-testid="stMain"] [data-testid="stFormSubmitButton"] button,
  [data-testid="stMain"] [data-testid="stDownloadButton"] button,
  [data-testid="stMain"] [data-testid="stLinkButton"] a,
  [data-testid="stMain"] input,
  [data-testid="stMain"] textarea,
  [data-testid="stSidebar"] input,
  [data-testid="stSidebar"] button {{
    min-height: 44px !important;
    min-width: 44px !important;
  }}
  [data-testid="stNumberInputContainer"],
  [data-testid="stSelectbox"] > div,
  [data-testid="stMultiSelect"] > div {{
    height: auto !important;
    min-height: 44px !important;
    overflow: visible !important;
  }}
  [data-testid="stNumberInputField"] {{
    min-height: 44px !important;
    height: 44px !important;
  }}
  [data-testid="stNumberInputStepUp"],
  [data-testid="stNumberInputStepDown"],
  [data-testid="stNumberInputClearButton"],
  [data-testid="stTimeInputClearButton"],
  [data-testid="stSelectbox"] button,
  [data-testid="stMultiSelect"] button {{
    min-width: 44px !important;
    width: 44px !important;
    min-height: 44px !important;
    height: 44px !important;
    flex: 0 0 44px !important;
  }}
  [data-testid="stElementContainer"]:has(.trt-line-cards) + [data-testid="stElementContainer"]:has([data-testid="stDataFrame"]),
  [data-testid="stElementContainer"]:has(.trt-line-cards) + [data-testid="stElementContainer"]:has([data-testid="stDataEditor"]) {{
    display: none;
  }}
  .trt-line-cards {{
    display: block;
  }}
  [data-testid="stMain"] [data-testid="stElementContainer"]:has([data-testid="stDataEditor"]),
  [data-testid="stMain"] [data-testid="stElementContainer"]:has([data-testid="stDataFrame"]) {{
    overflow-x: auto;
  }}
  [data-testid="stMain"] [data-testid="stDataFrame"],
  [data-testid="stMain"] [data-testid="stDataEditor"] {{
    width: 720px !important;
    min-width: 720px !important;
  }}
  header[data-testid="stHeader"] button,
  [data-testid="stToolbar"] button,
  [data-testid="stToolbar"] a,
  [data-testid="stExpandSidebarButton"] button,
  [data-testid="stSidebarCollapseButton"] button {{
    min-width: 44px !important;
    min-height: 44px !important;
  }}
  [data-testid="stElementToolbar"] button,
  button[data-testid="stBaseButton-elementToolbar"] {{
    min-width: 44px !important;
    min-height: 44px !important;
    width: 44px !important;
    height: 44px !important;
  }}
  [data-testid="stPopoverButton"] {{
    min-width: 44px !important;
    min-height: 44px !important;
    height: 44px !important;
  }}
  [data-testid="stExpander"] details summary,
  [data-testid="stExpander"] summary {{
    min-height: 44px !important;
  }}
  [class*="st-key-export_open_pdf_folder"],
  [class*="st-key-jobs_pdfdir_"],
  [class*="st-key-export_open_test_sandbox"],
  [class*="st-key-inv_open_test_sandbox"] {{
    display: none !important;
  }}
}}
[class*="st-key-jobs_caltoday_"] [data-testid="stButton"] button {{
  box-shadow: inset 0 0 0 2px {_ACCENT} !important;
  font-weight: 700;
}}
[class*="st-key-jobs_caltoday_"] button[data-testid="stBaseButton-secondary"] {{
  background: rgba(196, 163, 90, 0.18) !important;
}}
[data-testid="stElementContainer"]:has(#trt-boot) {{
  display: none !important;
  height: 0 !important;
  min-height: 0 !important;
  margin: 0 !important;
  padding: 0 !important;
}}
@media (max-width: 640px) {{
  [data-testid="stMainBlockContainer"] {{
    padding-top: 2.75rem !important;
  }}
  [data-testid="stColumn"]:has([class*="st-key-pipe_empty_"]) {{
    display: none !important;
  }}
  [data-testid="stHorizontalBlock"]:not(:has(> :nth-child(7))) {{
    flex-wrap: wrap !important;
  }}
  [data-testid="stHorizontalBlock"]:not(:has(> :nth-child(7))) > div {{
    min-width: 100% !important;
    width: 100% !important;
    flex: 1 1 100% !important;
  }}
  /* The month is the one 7-column row. Streamlit wraps every column
     block on a narrow screen, which would turn the week into a list. */
  [data-testid="stHorizontalBlock"]:has(> :nth-child(7)) {{
    flex-wrap: nowrap !important;
  }}
  [data-testid="stHorizontalBlock"]:has(> :nth-child(7)) > div {{
    min-width: 0 !important;
    width: auto !important;
    flex: 1 1 0% !important;
  }}
  /* Day buttons only. Pipeline and List keep the ellipsis above.
     Seven columns still fit at 44px on a 390px screen. */
  [data-testid="stHorizontalBlock"]:has(> :nth-child(7)) [data-testid="stButton"] button {{
    padding: 0.15rem !important;
    height: auto !important;
    min-height: 44px !important;
    min-width: 0 !important;
  }}
  [data-testid="stHorizontalBlock"]:has(> :nth-child(7)) [data-testid="stButton"] button p {{
    text-overflow: clip !important;
    overflow: hidden;
    white-space: pre-line !important;
    text-align: center;
    font-size: 0.75rem;
    line-height: 1.05;
  }}
}}
@media (min-width: 641px) {{
  .et-page-rule {{
    margin: 0.45rem 0 1.35rem 0;
  }}
  .et-section-label {{
    margin-top: 1.05rem;
  }}
  [class*="st-key-jobs_chip_"] {{
    padding: 1rem 1.15rem;
  }}
  [data-testid="stHorizontalBlock"]:has(> :nth-child(7)) [data-testid="stButton"] button {{
    padding: 0.28rem 0.08rem !important;
    min-height: 2.55rem;
  }}
}}
</style>"""
    )


# Desk card wrappers ( light pages, Ed Nov 9). Desk only: estimator_app
# calls apply_desk only when not ON_IPHONE, and desk_card draws nothing
# extra when desk is False, so the iPhone Streamlit view keeps its layout.
DESK_CARD_PREFIX = "et_"
_NO_WRAP_PREFIXES = ("jobs_chip_", "di_", "rcpt_")


def apply_desk() -> None:
    """Desk-only card look. Never call this on the iPhone Streamlit view."""
    st.html(
        f"""<style>
[class*="st-key-et_"] {{
  background: #fff;
  border: 1px solid #E3DCD0 !important;
  border-radius: 6px !important;
  padding: 1rem 1.15rem;
  box-shadow: 0 1px 2px rgba(31, 26, 20, 0.04);
}}
.et-card {{
  background: #fff;
  border: 1px solid #E3DCD0;
  border-radius: 6px;
  padding: 1rem 1.15rem;
  margin-bottom: 1rem;
  box-shadow: 0 1px 2px rgba(31, 26, 20, 0.04);
}}
.et-filter-bar {{
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
  margin-bottom: 1rem;
}}
.et-status-chip {{
  display: inline-block;
  padding: 0.18rem 0.55rem;
  border-radius: 12px;
  font-size: 0.78rem;
  font-weight: 500;
  background: {_WASH};
  color: {_INK};
}}
.et-action-row {{
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
  align-items: center;
  margin-top: 0.75rem;
}}
</style>"""
    )


def desk_card_key(name: str) -> str:
    """et_<page>_<section>. Never one of the existing jobs_chip_, di_, or rcpt_ keys."""
    text = str(name or "").strip()
    if not text:
        raise ValueError("desk card needs a name")
    full = text if text.startswith(DESK_CARD_PREFIX) else DESK_CARD_PREFIX + text
    inner = full[len(DESK_CARD_PREFIX):]
    if not inner or inner.startswith(_NO_WRAP_PREFIXES):
        raise ValueError(f"desk card key {full!r} would wrap an existing widget key")
    return full


@contextmanager
def desk_card(desk: bool, name: str):
    """Desk: a bordered card keyed et_<page>_<section> around a section.
 Phone (desk False): no container at all, so the layout is unchanged.
 Wrapping does not change widget ids or session keys."""
    key = desk_card_key(name)
    if not desk:
        yield
        return
    with st.container(border=True, key=key):
        yield


def page_header(title: str) -> None:
    st.header(title)
    cap = tree_caption()
    if cap:
        st.caption(cap)
    st.html("<div class='et-page-rule'></div>")


def section_label(text: str) -> None:
    """Short bold Jobs section label. Same weight on Pipeline, List, and Month."""
    import html as _html

    st.markdown(
        f"<p class='et-section-label'>{_html.escape(str(text))}</p>",
        unsafe_allow_html=True,
    )
