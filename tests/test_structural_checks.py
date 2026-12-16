"""audit_component checks the SHAPE rules a regex cannot see.

xma.info found audits passing code that broke three STRICT rules:

- Rule 19: one condition repeated across several CSS props of an element
  (up to six props, 11 elements) instead of an `isX` + `'.isX'` block;
- Rule 65: links and cards with `:hover` but no `:active`;
- Rule 68: 17 call sites overriding a built-in Button's padding.

One module, symbols_mcp/checks/structural.cjs, runs in both servers (the
Python one through `node`). Every finding is a warning naming the rule by
its current RULES.md number. Fixtures below follow the report's examples;
the clean ones are the forms the rules ask for. The existing validator
fixtures must stay clean.

The XMA report (item 19) added Rule 66: its own wrong example — a Clear
button gated by `if:` in a row — passed audit_component with no word about
it. A state-driven `if:` on an element in flow beside siblings is now a
warning (frank-audit FA813, opt-in there).

A fourth report item — a reactive `fill`/`color`/`background` under a
`:hover` block for the same property — is NOT a check: the runtime emits
that block's declaration with `!important`, so the hover wins (pinned by
tests/runtime_examples/run.mjs, case reactiveBaseBlocksWin).

Decision 2026-10-26 ("go recommended"): Rule 66 skips two in-place swaps,
as frank-audit FA813 does — a run of adjacent gated siblings of which
exactly one shows in every case (a loading view and its content), and an
empty note beside the list it stands for. "At most one shows" (a status
line that goes blank) stays a warning. A member whose base sets a `state:`
of its own refuses the swap. The allow comments frank-audit reads apply
here too: `// frank-allow FA810` … `FA813` for one line,
`// frank-allow-block FA813: <why>` for an element's direct children; an
FA813 allow that covers no finding is a warning of its own. frank-audit's
FA813-mcp-agreement test compares the two readers case by case.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from symbols_mcp import server
from symbols_mcp.core import frank

ROOT = Path(__file__).resolve().parent.parent
NODE_SERVER = ROOT / "bin" / "symbols-mcp.cjs"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

REPEATED_CONDITION = """export const Tab = {
  extends: 'Link',
  padding: 'A B',
  color: (el, s) => s.root.tab === el.key ? 'title' : 'caption',
  fontWeight: (el, s) => (s.root.tab === el.key) ? '600' : '400',
  borderColor: (e, st) => st.root.tab === e.key ? 'primary' : 'transparent',
  opacity: (el, s) => { return s.root.tab === el.key ? 1 : 0.6 },
  ':hover': { color: 'title' },
  ':active': { color: 'title' }
}
"""

ISX_FORM = """export const Tab = {
  extends: 'Link',
  color: 'caption',
  isActive: (el, s) => s.root.tab === el.key,
  '.isActive': { color: 'title', fontWeight: '600', borderColor: 'primary' },
  ':hover': { color: 'title' },
  ':active': { color: 'title' },
  text: (el, s) => s.root.tab === el.key ? 'On' : 'Off',
  hide: (el, s) => s.root.tab === el.key ? false : true
}
"""

TWO_PROPS_SHARE = """export const Chip = {
  color: (el, s) => s.on ? 'title' : 'caption',
  background: (el, s) => s.on ? 'gray1' : 'transparent',
  opacity: (el, s) => s.busy ? 0.5 : 1
}
"""

HOVER_NO_ACTIVE = """export const FooterLink = {
  extends: 'Link',
  color: 'caption',
  ':hover': { color: 'title' }
}

export const ProductCard = {
  onClick: (e, el) => el.call('openProduct', el.key),
  ':hover': { background: 'gray1' }
}

export const List = {
  More: { extends: 'Button', text: 'More', ':hover': { background: 'gray1' } }
}
"""

HOVER_AND_ACTIVE = """export const FooterLink = {
  extends: 'Link',
  ':hover': { color: 'title' },
  ':active': { color: 'caption' }
}

export const Panel = { ':hover': { background: 'gray1' } }

export const Row = {
  Cta: { extends: 'PillLink', href: '/x', ':hover': { background: 'gray1' } },
  ShopLink: { href: '/shop', ':hover': { color: 'title' } }
}
"""

BUTTON_PADDING = """export const Toolbar = {
  Button: { text: 'Save', padding: 'Z A' },
  Close: { extends: 'IconButton', icon: 'x', height: 'B' },
  Button_more: { text: 'More', minHeight: 'C', paddingInline: 'A' }
}
"""

BUTTON_CLEAN = """export const CompactButton = {
  extends: 'Button',
  minHeight: 'controlHCompact',
  padding: '0 Z',
  ':hover': { background: 'gray1' },
  ':active': { background: 'gray2' }
}

export const Toolbar = {
  CompactButton: { text: 'Save' },
  Button: { text: 'Save', width: '100%', theme: 'primary' },
  Badge: { extends: 'Flex', padding: 'X Z' }
}
"""

# RULES.md Rule 66's wrong example, as the XMA report quotes it.
IF_IN_FLOW = """export const SearchBar = {
  flow: 'x',
  Field: { extends: 'Input' },
  ClearBtn: { extends: 'Button', if: (el, s) => !!s.root.query, text: (el) => el.call('polyglot', 'clear') }
}

export const Row = {
  Label: { text: 'x' },
  Badge: { if: ({ state }) => state.count > 0 },
  Spinner: { if: (el) => !!el.state.loading }
}
"""

# The right form, and every shape that moves nothing.
IF_QUIET = """export const SearchBar = {
  flow: 'x',
  Field: { extends: 'Input' },
  ClearBtn: {
    extends: 'Button',
    visibility: (el, s) => (s.root.query ? 'visible' : 'hidden'),
    pointerEvents: (el, s) => (s.root.query ? 'auto' : 'none'),
    tabindex: (el, s) => (s.root.query ? '0' : '-1'),
    aria: { hidden: (el, s) => (s.root.query ? null : 'true') }
  }
}

export const Row = {
  Label: { text: 'x' },
  Tip: { position: 'absolute', if: (el, s) => s.tip },
  Toast: { position: 'fixed', if: (el, s) => s.toast },
  Menu: { extends: 'Dropdown', if: (el, s) => s.open },
  ModalRoot: { if: (el, s) => s.modal },
  Icon: { if: (el) => !!el.parent.icon },
  Never: { if: false }
}

export const Alone = {
  Badge: { if: (el, s) => s.count > 0 }
}
"""

# In-place swaps: nothing on screen moves, so no Rule 66 warning.
IF_SWAPS = """export const Panel = {
  Title: { text: 'x' },
  Loading: { if: (el, s) => s.status === 'loading' },
  Content: { if: (el, s) => s.status !== 'loading' }
}

export const Wizard = {
  Title: { text: 'x' },
  Ask: { if: (el, s) => s.step === 'ask' },
  Code: { if: (el, s) => s.step === 'code' },
  Done: { if: (el, s) => s.step !== 'ask' && s.step !== 'code' }
}

export const Deals = {
  Title: { text: 'x' },
  Rows: { children: (el, s) => s.deals },
  NoDeals: { if: (el, s) => !s.deals.length }
}
"""

# Not a swap: at most one shows (a status line goes blank), or a member's
# base sets a state of its own (its `s` is another state).
IF_NOT_SWAPS = """export const SaveStatus = {
  Title: { text: 'x' },
  Saving: { if: (el, s) => s.status === 'saving' },
  Saved: { if: (el, s) => s.status === 'saved' }
}

export const Spinner = { state: { tick: 0 } }

export const Loader = {
  Title: { text: 'x' },
  Spinner: { if: (el, s) => s.loading },
  Content: { if: (el, s) => !s.loading }
}
"""

# The allow comments frank-audit reads.
IF_ALLOWED = """// frank-allow-block FA813: the toolbar's tools come and go with the query
export const Bar = {
  Title: {},
  Clear: { if: (el, s) => !!s.q },
  Count: { if: (el, s) => s.n > 0 },
  Panel: {
    Head: {},
    Note: { if: (el, s) => !!s.note }
  }
}

export const Row = {
  Label: {},
  // frank-allow FA813: the badge is meant to come and go
  Badge: { if: (el, s) => s.count > 0 },
  // frank-allow FA813: the icon comes with the props
  Icon: { if: (el) => !!el.parent.icon }
}

export const Steps = {
  // frank-allow-block FA813
  Form: {
    Title: {},
    Hint: { if: (el, s) => !!s.hint }
  }
}

export const FooterLink = {
  extends: 'Link',
  // frank-allow FA811
  ':hover': { color: 'title' }
}
"""

# The fixtures of the other validator tests (Python and Node).
EXISTING = [
    """export const PriceCard = {
  padding: 'A',
  Title: { tag: 'h3', text: '{{ pricing.title | polyglot }}' }
}
""",
    """export const formatPrice = function formatPrice (value, currency) {
  const n = Number(value) || 0
  return n.toFixed(2) + ' ' + (currency || '')
}
""",
    """export const Card = (label) => ({
  padding: 'A',
  text: label
})
""",
    """export const cardProps = function cardProps (label) {
  return { padding: 'A', text: label }
}
""",
    "export default { lang: 'en' }\n",
]


def _python(code):
    return server._structural_checks(code)


def _rules(found):
    return [f["message"].split("]")[0].lstrip("[") for f in found]


def test_rule_19_one_condition_on_four_props():
    found = _python(REPEATED_CONDITION)
    assert _rules(found) == ["Rule 19"]
    msg = found[0]["message"]
    assert "s.root.tab === el.key" in msg
    assert "4 CSS props (color, fontWeight, borderColor, opacity)" in msg
    assert found[0]["line"] == 4


def test_rule_19_quiet_for_isx_text_and_two_props():
    assert _python(ISX_FORM) == []
    assert _python(TWO_PROPS_SHARE) == []


def test_rule_65_hover_without_active():
    found = _python(HOVER_NO_ACTIVE)
    assert _rules(found) == ["Rule 65", "Rule 65", "Rule 65"]
    assert [f["line"] for f in found] == [4, 9, 13]
    assert "List › More" in found[2]["message"]


def test_rule_65_quiet_with_active_static_or_project_base():
    assert _python(HOVER_AND_ACTIVE) == []


def test_rule_68_button_call_sites():
    found = _python(BUTTON_PADDING)
    assert _rules(found) == ["Rule 68", "Rule 68", "Rule 68"]
    assert "overrides padding" in found[0]["message"]
    assert "IconButton call site overrides height" in found[1]["message"]
    assert "overrides minHeight, paddingInline" in found[2]["message"]


def test_rule_68_quiet_for_a_variant_and_other_props():
    assert _python(BUTTON_CLEAN) == []


def test_rule_66_state_driven_if_in_flow():
    found = _python(IF_IN_FLOW)
    assert _rules(found) == ["Rule 66", "Rule 66", "Rule 66"]
    assert [f["line"] for f in found] == [4, 9, 10]
    assert "SearchBar › ClearBtn: `if:` adds and removes this element" in found[0]["message"]
    for word in ("visibility", "pointerEvents", "tabindex", "aria.hidden", "FA813"):
        assert word in found[0]["message"]


def test_rule_66_quiet_for_the_right_form_and_out_of_flow_elements():
    assert _python(IF_QUIET) == []


def test_rule_66_skips_a_swap_in_place():
    assert _python(IF_SWAPS) == []


def test_rule_66_keeps_at_most_one_and_a_stateful_member():
    found = _python(IF_NOT_SWAPS)
    assert _rules(found) == ["Rule 66"] * 4
    assert [f["line"] for f in found] == [3, 4, 11, 12]
    assert "SaveStatus › Saving" in found[0]["message"]
    assert "Loader › Spinner" in found[2]["message"]


# ctbs 11-27: a sign-in form's two steps (`s.step === 'email'`,
# `s.step === 'code'`) read as a false alarm. `step` can hold a third value,
# so "at most one shows" is right and stays a warning (frank-audit FA813
# reports it the same way); the warning now names the run and the gate to
# write as the negation of the others, and that form is skipped.
SIGNIN_STEPS = """export const SignIn = {
  state: { step: 'email' },
  EmailStep: { if: (el, s) => s.step === 'email', text: 'email' },
  CodeStep: { if: (el, s) => s.step === 'code', text: 'code' },
  Status: { tag: 'p', text: 'status' }
}
"""


def test_rule_66_at_most_one_names_the_run_and_the_gate_to_negate():
    found = _python(SIGNIN_STEPS)
    assert [f["line"] for f in found] == [3, 4]
    for f in found:
        assert "EmailStep, CodeStep never show together but can all be hidden at once" in f["message"]
        assert "write the gate of CodeStep as the negation of the others" in f["message"]
        assert f["message"].endswith("(frank-audit FA813, opt-in)")
    complement = SIGNIN_STEPS.replace("s.step === 'code'", "s.step !== 'email'")
    assert _python(complement) == []


def test_rule_66_no_run_hint_for_a_lone_gate():
    for f in _python(IF_IN_FLOW):
        assert "never show together" not in f["message"]


def test_rule_66_reads_the_allow_comments_and_reports_the_unused():
    found = _python(IF_ALLOWED)
    lines = [(f["line"], f["message"]) for f in found]
    # the block allow covers Bar's direct children (Clear, Count), not Note
    assert [l for l, m in lines if "Bar ›" in m] == [8]
    # the used line allow is silent; the one above a props gate is reported
    assert (16, "[Rule 66] `frank-allow FA813` covers no FA813 finding (line 17 has none) — remove it, or FA813 from it") in lines
    assert not any("Row › Badge" in m for l, m in lines)
    # a block allow without a reason allows nothing and says so
    assert (21, "[Rule 66] `frank-allow-block FA813` needs a reason after the rule id (`// frank-allow-block FA813: <why>`) — it allows nothing until it has one") in lines
    assert any(l == 24 and "Steps › Form › Hint" in m for l, m in lines)
    # another rule's line allow: Rule 65 is quiet on FooterLink
    assert not any(m.startswith("[Rule 65]") for l, m in lines)
    assert len(found) == 4


def test_python_report_lists_rule_66(monkeypatch):
    monkeypatch.setattr(frank, "FRANK_AUDIT_URL", None)
    monkeypatch.setattr(frank, "_run_frank_audit", lambda *a, **k: {"ok": True, "findings": []})
    out = server.audit_component(IF_IN_FLOW)
    assert out.split("## Warnings")[1].count("[Rule 66]") == 3


@pytest.mark.parametrize("code", EXISTING)
def test_existing_fixtures_stay_clean(code):
    assert _python(code) == []


def test_python_report_lists_the_warnings(monkeypatch):
    monkeypatch.setattr(frank, "FRANK_AUDIT_URL", None)
    monkeypatch.setattr(frank, "_run_frank_audit", lambda *a, **k: {"ok": True, "findings": []})
    out = server.audit_component(REPEATED_CONDITION + HOVER_NO_ACTIVE + BUTTON_PADDING)
    warnings = out.split("## Warnings")[1]
    assert warnings.count("[Rule 19]") == 1
    assert warnings.count("[Rule 65]") == 3
    assert warnings.count("[Rule 68]") == 3
    assert "0 errors, 7 warnings" in out


def _node_audit(code):
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "audit_component", "arguments": {"component_code": code}}}),
    ]
    proc = subprocess.run(["node", str(NODE_SERVER)], input="\n".join(lines) + "\n",
                          capture_output=True, text=True, timeout=60)
    reply = next(json.loads(l) for l in proc.stdout.split("\n") if l.startswith("{") and '"id":1' in l)
    return reply["result"]["content"][0]["text"]


@pytest.mark.parametrize("code", [REPEATED_CONDITION, HOVER_NO_ACTIVE, BUTTON_PADDING, ISX_FORM, BUTTON_CLEAN, IF_IN_FLOW, IF_QUIET, IF_SWAPS, IF_NOT_SWAPS, IF_ALLOWED])
def test_node_server_reports_the_same_findings(code):
    text = _node_audit(code)
    for f in _python(code):
        assert f["message"] in text
    for rule in ("[Rule 19]", "[Rule 65]", "[Rule 66]", "[Rule 68]"):
        assert text.count(rule) == sum(1 for f in _python(code) if f["message"].startswith(rule))
