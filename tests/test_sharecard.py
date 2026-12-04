import pytest
import web.sharecard as mod

CASES = [
    ("shc_param_route", (1,)),
    ("shc_encode", (1,)),
    ("shc_link_rebuild", (1,)),
    ("shc_image_fit", (1,)),
    ("shc_source_isolate", (1,)),
    ("shc_once_consume", (1,)),
    ("load_sharecard", (1,)),
    ("build_sharecard", (1,)),
    ("render_sharecard", (1,)),
    ("validate_sharecard", (1,)),
    ("metrics_sharecard", (1,)),
    ("audit_sharecard", (1,)),
    ("fallback_sharecard", (1,)),
    ("determinism_sharecard", (1,)),
    ("replay_sharecard", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
