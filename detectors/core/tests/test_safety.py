import logging

import pytest

from detectors.core import safety


@pytest.mark.parametrize("name", [
    # rule pack patterns
    "MY_INFERENCE_ENDPOINT", "SOME_MODEL_URL", "TEAM_MODEL_ENDPOINT", "LLM_BASE_URL",
    "VLLM_SERVER_URL",
    # peer group / headroom names
    "MODEL_ENDPOINT", "INFERENCE_URL", "model_endpoint", "inference_url",
    # widened by the union
    "MY_INFERENCE_URL", "MODEL_ENDPOINT_X",
])
def test_inference_names_are_refused(name):
    assert safety.find_inference_env({name: "x"}) == [name]


@pytest.mark.parametrize("name", [
    "PROM_TOKEN", "PROM_URL", "PROMETHEUS_URL", "KUBECONFIG", "PATH", "HOME", "MODEL_NAME",
    "MY_INFERENCE",
    # vendor API-key names are not refused (A4)
    "OPEN" "AI_API_KEY", "OPEN" "AI_BASE_URL", "AZURE_OPEN" "AI_KEY", "AZURE_OPEN" "AI_ENDPOINT",
    "ANTHR" "OPIC_API_KEY", "ANTHR" "OPIC_BASE_URL", "my_anthr" "opic_key",
])
def test_unrelated_and_vendor_names_are_not_refused(name):
    assert safety.find_inference_env({name: "x"}) == []


def test_the_pattern_list_names_no_vendor():
    joined = " ".join(safety.INFERENCE_ENV_PATTERNS)
    assert "OPEN" "AI" not in joined and "ANTHR" "OPIC" not in joined
    assert any("MODEL" in p for p in safety.INFERENCE_ENV_PATTERNS)
    assert any("INFERENCE" in p for p in safety.INFERENCE_ENV_PATTERNS)


def test_inference_name_refused_even_when_empty_by_default():
    assert safety.find_inference_env({"MODEL_ENDPOINT": ""}) == ["MODEL_ENDPOINT"]
    assert safety.find_inference_env({"MODEL_ENDPOINT": ""}, require_value=True) == []


def test_a_tool_may_pass_its_own_patterns():
    assert safety.find_inference_env({"MODEL_ENDPOINT_X": "1"},
                                     patterns=("MODEL_ENDPOINT", "INFERENCE_URL")) == []


@pytest.mark.parametrize("name", safety.WRITE_CREDENTIAL_ENV_NAMES)
def test_write_credential_refused_when_the_name_merely_exists(name):
    assert safety.find_write_credentials({name: ""}) == [name]
    assert safety.find_write_credentials({name: ""}, require_value=True) == []
    assert safety.find_write_credentials({name: "tok"}, require_value=True) == [name]


def test_write_credentials_are_exact_names():
    assert safety.find_write_credentials({"kube_token": "x", "KUBE_TOKEN_X": "y"}) == []


def test_kube_module_check_uses_find_spec_and_imports_nothing():
    asked = []

    def finder(name):
        asked.append(name)
        return object() if name == "openshift" else None

    assert safety.find_kube_modules(find_spec=finder) == ["openshift"]
    assert asked == list(safety.KUBE_MODULES)


def test_kube_module_check_on_this_environment_is_clean():
    # A11: Ascender's environment must not have the Kubernetes library.
    assert safety.find_kube_modules() == []


def test_check_environment_orders_refusals():
    env = {"KUBE_TOKEN": "", "MODEL_ENDPOINT": "x"}
    refusals = safety.check_environment(env, find_spec=lambda n: object() if n == "kubernetes" else None)
    assert [r.check for r in refusals] == ["inference_env", "write_credential", "kube_module"]
    assert safety.names_in(refusals, "write_credential") == ["KUBE_TOKEN"]


def test_startup_check_raises_with_every_problem():
    with pytest.raises(safety.SafetyError) as exc:
        safety.startup_check({"MODEL_ENDPOINT": "x", "OC_TOKEN_ADMIN": "y"}, find_spec=lambda n: None)
    assert "MODEL_ENDPOINT" in str(exc.value) and "OC_TOKEN_ADMIN" in str(exc.value)


def test_startup_check_passes_a_clean_agent_shell():
    env = {"PATH": "/bin", "ANTHR" "OPIC_API_KEY": "sk-not-real", "OPEN" "AI_API_KEY": "sk-not-real"}
    assert safety.startup_check(env, find_spec=lambda n: None) == {
        "no_inference_config": True, "no_write_credentials": True, "no_kube_client": True}


def test_config_error_is_a_safety_error():
    assert issubclass(safety.ConfigError, safety.SafetyError)


# --- scrubbing --------------------------------------------------------------- #

def test_scrub_text_and_placeholders():
    assert safety.scrub("a SECRET b", "SECRET") == "a *** b"
    assert safety.scrub("a SECRET b", ["SECRET"], safety.PLACEHOLDER_REDACTED) == "a [REDACTED] b"
    assert safety.scrub("nothing", None) == "nothing"
    assert safety.scrub("x", "") == "x"


def test_scrub_replaces_the_longer_secret_whole():
    assert safety.scrub("tok-123456", ["tok", "tok-123456"]) == "***"


def test_scrub_obj_keys_and_nested_values():
    body = {"SECRET": ["x SECRET", {"k": "SECRET"}], "n": 1, "t": ("SECRET",)}
    assert safety.scrub_obj(body, "SECRET") == {"***": ["x ***", {"k": "***"}], "n": 1, "t": ["***"]}
    assert safety.scrub_obj(body, ()) is body


def test_scrub_filter_on_a_logger():
    log = logging.getLogger("core-test-scrub")
    records = []

    class Keep(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    log.handlers[:] = [Keep()]
    log.propagate = False
    holder = {"tok": None}
    log.addFilter(safety.ScrubFilter(lambda: holder["tok"]))
    holder["tok"] = "sha256~abcdefabcdefabcdefabcdef"
    log.warning("failed with %s", "Bearer sha256~abcdefabcdefabcdefabcdef")
    assert records == ["failed with Bearer ***"]
