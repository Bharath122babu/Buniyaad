"""Policy rules as pure functions, then enforced end to end through the actor on fixture pages."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ff.devices.browser.policy import (
    DomainPolicy,
    MappingSecretStore,
    control_risk,
    dialog_risk,
    enter_risk,
    redact,
    resolve_secrets,
    type_refusal,
)
from ff.tools.spec import NeedsApproval, ToolError

from .helpers import needs_node, ref_of, url

# ---- domains --------------------------------------------------------------------------------------


def test_domain_globs() -> None:
    p = DomainPolicy(allow=("*.gov.in", "shop-*.example.com"), resolver=None)
    assert p.check("https://gov.in/") is None
    assert p.check("https://udyamregistration.gov.in/x") is None
    assert p.check("https://a.b.gov.in/") is None
    assert p.check("https://shop-1.example.com/") is None
    assert "not on the allow list" in p.check("https://evilgov.in/")
    assert "not on the allow list" in p.check("https://gov.in.evil.example/")
    assert "not on the allow list" in p.check("https://example.com/")


def test_deny_wins_and_schemes_and_credentials() -> None:
    p = DomainPolicy(allow=("*.example.com",), deny=("ads.example.com",), resolver=None)
    assert "deny list" in p.check("https://ads.example.com/")
    assert p.check("about:blank") is None
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi", "chrome://settings"):
        assert "only http and https" in p.check(bad)
    assert "user name or password" in p.check("https://me:pw@www.example.com/")
    with pytest.raises(ToolError, match="Not opened"):
        p.require("https://ads.example.com/")


def test_private_addresses_refused_unless_allowed() -> None:
    p = DomainPolicy(resolver=None)
    for local in ("http://127.0.0.1:8000/api/approvals", "http://localhost:3000/", "http://[::1]/",
                  "http://10.0.0.5/", "http://169.254.169.254/latest/meta-data", "http://printer.local/"):
        assert "local and private" in p.check(local), local
    assert DomainPolicy(allow_private=True, resolver=None).check("http://localhost:3000/") is None
    resolved = DomainPolicy(resolver=lambda host: ["10.1.2.3"])
    assert "resolves to a local or private address" in resolved.check("https://rebind.example/")
    assert DomainPolicy(resolver=lambda host: ["93.184.216.34"]).check("https://example.org/") is None
    assert DomainPolicy(resolver=lambda host: []).check("https://does-not-resolve.example/") is None


def test_bad_pattern_rejected() -> None:
    with pytest.raises(ValueError):
        DomainPolicy(allow=("https://gov.in/*",))


# ---- controls -------------------------------------------------------------------------------------


def desc(**kw: Any) -> dict[str, Any]:
    base = {"found": True, "tag": "button", "type": "button", "role": "button", "name": "", "text": "",
            "is_submit": False, "in_form": False, "form_method": "", "form_has_password": False,
            "form_is_search": False, "editable": False}
    base.update(kw)
    return base


@pytest.mark.parametrize("name", ["Pay now", "Place order", "Sign in", "Log in", "I agree", "Accept all",
                                  "Delete account", "Buy now", "Submit", "Checkout", "Confirm payment"])
def test_risky_controls_need_approval(name: str) -> None:
    assert control_risk(desc(name=name))


def test_submit_buttons_need_approval_except_get_search() -> None:
    assert control_risk(desc(name="Register", is_submit=True, in_form=True, form_method="post")) == \
        "it submits a form"
    search = desc(name="Search", is_submit=True, in_form=True, form_method="get", form_is_search=True)
    assert control_risk(search) is None
    assert control_risk(dict(search, form_has_password=True)) == "it submits a form"
    assert control_risk(desc(name="Check name")) is None
    assert control_risk(desc(name="Display options")) is None          # no word match inside other words


def test_enter_risk() -> None:
    field = desc(tag="input", type="text", role="textbox", editable=True, in_form=True, form_method="post")
    assert enter_risk(field) == "Enter in this field submits its form"
    assert enter_risk(dict(field, form_method="get", form_is_search=True)) is None
    assert enter_risk(dict(field, in_form=False)) is None
    assert enter_risk(desc(name="Pay now"))
    assert enter_risk({"found": False}) is None


def test_type_refusals() -> None:
    assert type_refusal(desc(tag="input", is_password=True)) == "password fields are hers to type"
    assert type_refusal(desc(tag="input", autocomplete="one-time-code"))
    assert type_refusal(desc(tag="input", autocomplete="cc-number"))
    for label in ("OTP", "Card number", "CVV", "Aadhaar number", "PAN", "UPI PIN", "Verification code"):
        assert type_refusal(desc(tag="input", name=label)), label
    assert type_refusal(desc(tag="input", input_name="otp_code"))
    assert type_refusal(desc(tag="input", input_name="card_pin"))
    assert type_refusal(desc(tag="input", name="District")) is None
    assert type_refusal(desc(tag="input", name="Company name")) is None


def test_dialog_risk() -> None:
    assert dialog_risk("Delete this item permanently?")
    assert dialog_risk("Leave this page? Changes you made may not be saved.")
    assert dialog_risk("Your city?") is None


# ---- secrets --------------------------------------------------------------------------------------


def test_secret_resolution_and_redaction() -> None:
    store = MappingSecretStore({"key": "pk-live-7731", "tiny": "ab"})
    text, names = resolve_secrets("token <secret>key</secret>!", store)
    assert text == "token pk-live-7731!" and names == ["key"]
    with pytest.raises(ToolError, match="no secret named"):
        resolve_secrets("<secret>missing</secret>", store)
    with pytest.raises(ToolError, match="too short"):
        resolve_secrets("<secret>tiny</secret>", store)
    with pytest.raises(ToolError, match="no secret named"):
        resolve_secrets("<secret>key</secret>", None)
    obs = {"state_text": 'value="pk-live-7731"', "tabs": [{"title": "pk-live-7731"}], "n": 3}
    assert redact(obs, store) == {"state_text": 'value="<secret>key</secret>"',
                                  "tabs": [{"title": "<secret>key</secret>"}], "n": 3}
    assert redact("ab ab", store) == "ab ab"                       # values below the minimum are never used


# ---- enforced through the actor -------------------------------------------------------------------


@needs_node
def test_navigation_to_denied_or_private_domains_refused(make_actor: Any) -> None:
    actor = make_actor()
    with pytest.raises(ToolError, match="deny list"):
        actor.navigate("https://evil.example/")
    with pytest.raises(ToolError, match="deny list"):
        actor.navigate("https://x.blocked.test/")
    with pytest.raises(ToolError, match="local and private"):
        actor.navigate("http://127.0.0.1:8000/api/approvals")
    with pytest.raises(ToolError, match="only http and https"):
        actor.navigate("file:///etc/passwd")
    with pytest.raises(ToolError, match="deny list"):
        actor.tabs("new", url="https://evil.example/")
    assert actor.snapshot()["url"] == "about:blank"


@needs_node
def test_redirect_to_denied_domain_refused(make_actor: Any, backend_factory: Any) -> None:
    b = backend_factory(redirects={url("hop"): "https://evil.example/landing"})
    actor = make_actor(b)
    with pytest.raises(ToolError, match="evil.example.*deny list"):
        actor.navigate(url("hop"))
    obs = actor.navigate(url("links.html"))
    with pytest.raises(ToolError, match="redirect.*evil.example"):
        actor.click(ref_of(obs, "Redirecting link"), "redirecting link")
    assert actor.snapshot()["url"] == url("links.html")


@needs_node
def test_link_and_popup_to_denied_domain_refused(make_actor: Any, backend_factory: Any) -> None:
    b = backend_factory()
    actor = make_actor(b)
    obs = actor.navigate(url("links.html"))
    with pytest.raises(ToolError, match="evil.example"):
        actor.click(ref_of(obs, "Bad site"), "bad link")
    with pytest.raises(ToolError, match="new tab.*evil.example"):
        actor.click(ref_of(obs, "Popup"), "popup button")
    obs = actor.snapshot()
    assert obs["url"] == url("links.html") and len(obs["tabs"]) == 1


@needs_node
def test_register_button_needs_approval_and_nothing_is_sent_before(make_actor: Any, backend_factory: Any) -> None:
    b = backend_factory()
    actor = make_actor(b)
    obs = actor.navigate(url("form.html"))
    actor.type(ref_of(obs, "Email address"), "sunita@example.in")    # required: an empty form is not sent
    ref = ref_of(obs, "Register")
    with pytest.raises(NeedsApproval) as asked:
        actor.click(ref, "the Register button")
    assert asked.value.title == 'Press button "Register" on fixtures.test?'
    assert "submits a form" in asked.value.detail and "the Register button" in asked.value.detail
    assert b.submissions == []
    actor.click(ref, "the Register button", approved=True)
    assert len(b.submissions) == 1 and b.submissions[0]["fields"]["password"] == "<hidden>"
    assert b.submissions[0]["fields"]["biz"] == "Sunita Tiffins"
    assert b.submissions[0]["fields"]["email"] == "sunita@example.in"


@needs_node
def test_terms_checkbox_needs_approval(make_actor: Any) -> None:
    actor = make_actor()
    obs = actor.navigate(url("form.html"))
    with pytest.raises(NeedsApproval, match="agree"):
        actor.click(ref_of(obs, "I agree to the terms"), "terms box")


@needs_node
def test_password_and_otp_fields_are_never_typed(make_actor: Any) -> None:
    actor = make_actor()
    obs = actor.navigate(url("form.html"))
    with pytest.raises(ToolError, match="password fields are hers"):
        actor.type(ref_of(obs, "Password"), "hunter22")
    with pytest.raises(ToolError, match="OTP"):
        actor.type(ref_of(obs, "OTP"), "123456")
    assert 'value="hunter22"' not in actor.snapshot(all_elements=True)["state_text"]


@needs_node
def test_enter_in_form_needs_approval_but_search_does_not(make_actor: Any, backend_factory: Any) -> None:
    b = backend_factory()
    actor = make_actor(b)
    obs = actor.navigate(url("form.html"))
    with pytest.raises(NeedsApproval) as asked:
        actor.type(ref_of(obs, "District"), "Gwalior", submit=True)
    assert "Enter in this field submits its form" in asked.value.detail
    actor.type(ref_of(obs, "District"), "Gwalior")                     # typing alone is fine
    with pytest.raises(NeedsApproval) as asked:
        actor.press("Enter")
    assert "Enter in this field submits its form" in asked.value.detail
    assert b.submissions == []
    actor.type(ref_of(obs, "Search schemes"), "mudra loan", submit=True)
    assert b.submissions == [{"action": url("search"), "method": "get", "fields": {"q": "mudra loan"},
                              "submitter": "Search"}]


@needs_node
def test_secrets_typed_but_never_echoed(make_actor: Any, backend_factory: Any) -> None:
    b = backend_factory()
    actor = make_actor(b)
    obs = actor.navigate(url("login.html"))
    obs = actor.type(ref_of(obs, "Partner key"), "<secret>partner_key</secret>")
    assert "pk-live-7731" not in repr(obs)
    assert 'value="<secret>partner_key</secret>"' in obs["state_text"]
    found = actor.find("pk-live")
    assert "pk-live-7731" not in repr(found)
    with pytest.raises(ToolError, match="no secret named"):
        actor.type(ref_of(obs, "Username"), "<secret>nope</secret>")
    with pytest.raises(NeedsApproval, match="Continue"):
        actor.click(ref_of(obs, "Continue"), "continue button")


@needs_node
def test_risky_dialog_needs_approval(make_actor: Any) -> None:
    actor = make_actor()
    obs = actor.navigate(url("links.html"))
    ref = ref_of(obs, "Remove item")
    # armed before any dialog was seen: the risky dialog that comes is still dismissed
    actor.dialog(True)
    obs = actor.click(ref, "remove button")
    note = next(n for n in obs["notes"] if "Delete this item permanently?" in n)
    assert "dismissed" in note and "needs her yes" in note
    assert ref_of(obs, "Remove item") == ref                              # dismissed: nothing deleted
    # now that the dialog is known, accepting it asks her
    with pytest.raises(NeedsApproval, match="dialog") as asked:
        actor.dialog(True)
    assert "Delete this item permanently?" in asked.value.detail
    # without arming, dialogs are dismissed
    obs = actor.click(ref, "remove button")
    assert any("dismissed" in n for n in obs["notes"])
    actor.dialog(True, approved=True)
    obs = actor.click(ref, "remove button")
    assert any("accepted" in n for n in obs["notes"])
    ref_of(obs, "Deleted")


@needs_node
def test_prompt_dialog_answered_and_disarmed_after_one_action(make_actor: Any) -> None:
    actor = make_actor()
    obs = actor.navigate(url("links.html"))
    ask = ref_of(obs, "Ask city")
    actor.dialog(True, "Gwalior")
    actor.click(ask, "ask button")
    assert "City: Gwalior" in actor.find("City:")["matches"][0]["snippet"]
    actor.click(ask, "ask button")                                       # not armed any more: dismissed
    assert "City: null" in actor.find("City:")["matches"][0]["snippet"]


@needs_node
def test_upload_paths_and_approval(make_actor: Any, backend_factory: Any, tmp_path: Path) -> None:
    b = backend_factory()
    actor = make_actor(b)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    cert = uploads / "certificate.pdf"
    cert.write_bytes(b"%PDF-1.4 test")
    secret = tmp_path / "id_rsa"
    secret.write_text("key")
    obs = actor.navigate(url("login.html"))
    ref = ref_of(obs, "Upload certificate")
    with pytest.raises(ToolError, match="outside the folders"):
        actor.upload(ref, str(secret))
    with pytest.raises(ToolError, match="outside the folders"):
        actor.upload(ref, str(uploads / ".." / "id_rsa"))
    with pytest.raises(ToolError, match="does not exist"):
        actor.upload(ref, str(uploads / "missing.pdf"))
    with pytest.raises(NeedsApproval, match="Upload certificate.pdf"):
        actor.upload(ref, str(cert))
    actor.upload(ref, str(cert), approved=True)
    assert b.uploads == [(ref, cert.resolve())]


@needs_node
def test_uploads_off_without_roots(make_actor: Any, tmp_path: Path) -> None:
    actor = make_actor(upload_roots=())
    f = tmp_path / "a.txt"
    f.write_text("x")
    with pytest.raises(ToolError, match="uploads are off"):
        actor.upload("e1", str(f))
