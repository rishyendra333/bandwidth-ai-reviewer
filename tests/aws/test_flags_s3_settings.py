import io
import tarfile

import pytest

from bwr.aws import flags, s3 as s3u
from bwr.aws.settings import Settings


def test_flag_defaults_without_appconfig():
    assert flags.get_flags(None) == flags.DEFAULTS
    assert flags.get_flags(Settings()) == flags.DEFAULTS


def test_flags_from_extension_merge_and_cache():
    s = Settings(appconfig_application="a", appconfig_environment="e", appconfig_profile="p")
    urls = []

    def fetch(url):
        urls.append(url)
        return {"kill_switch": True, "quotas": {"per_user_daily": 5}, "default_agents": "not-a-list", "x": 1}
    f = flags.get_flags(s, fetch=fetch, now=100.0)
    assert urls == ["http://localhost:2772/applications/a/environments/e/configurations/p"]
    assert f["kill_switch"] is True and f["quotas"]["per_user_daily"] == 5 and f["quotas"]["per_repo_daily"] == 100
    assert f["default_agents"] == "all" and "x" not in f
    assert flags.merge({"default_agents": ["security"]})["default_agents"] == ["security"]
    flags.get_flags(s, fetch=fetch, now=110.0)
    assert len(urls) == 1                       # cached
    flags.get_flags(s, fetch=lambda u: (_ for _ in ()).throw(OSError("down")), now=200.0)
    assert flags.get_flags(s, fetch=fetch, now=201.0)["kill_switch"] is True   # last good value kept


def test_settings_from_env():
    s = Settings.from_env({"BWR_ALLOWED_INSTALLATIONS": "1, 2,x", "BWR_AGENT_FUNCTIONS": '{"security": "arn:1"}',
                           "BWR_TRIGGER": "@bandwidth-reviewer-dev", "BWR_TABLE": "t"})
    assert s.allowed_installations == {1, 2} and s.agent_functions == {"security": "arn:1"}
    assert s.trigger == "@bandwidth-reviewer-dev" and s.table == "t"
    assert s.installation_allowed("2") and not s.installation_allowed(3) and not Settings().installation_allowed(1)
    assert Settings(github_api="https://ghe.example.com/api/v3").html_base == "https://ghe.example.com"


def test_tar_roundtrip_and_untar_rejects_escapes(tmp_path):
    src = tmp_path / "src"
    (src / "a").mkdir(parents=True)
    (src / "a" / "f.txt").write_text("hi")
    (src / "link").symlink_to("/etc/passwd")
    data = s3u.tar_dir(src)
    out = s3u.untar(data, tmp_path / "out")
    assert (out / "a" / "f.txt").read_text() == "hi" and not (out / "link").exists()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name in ("../evil.txt", "/abs.txt", "ok.txt"):
            ti = tarfile.TarInfo(name)
            ti.size = 1
            tf.addfile(ti, io.BytesIO(b"x"))
        sym = tarfile.TarInfo("sym")
        sym.type, sym.linkname = tarfile.SYMTYPE, "/etc"
        tf.addfile(sym)
    out = s3u.untar(buf.getvalue(), tmp_path / "out2")
    assert (out / "ok.txt").exists() and not (tmp_path / "evil.txt").exists() and not (out / "sym").exists()


@pytest.mark.parametrize("fn,args,key", [(s3u.raw_key, ("o/r", "abc"), "raw/o/r/abc.tar.gz"),
                                         (s3u.bundle_key, ("r-1",), "runs/r-1/bundle.tar.gz"),
                                         (s3u.agent_key, ("r-1", "security"), "runs/r-1/agents/security.json"),
                                         (s3u.review_key, ("r-1",), "runs/r-1/review.json"),
                                         (s3u.contract_key, ("r-1",), "runs/r-1/contract.json")])
def test_contract_keys(fn, args, key):
    assert fn(*args) == key


def test_presigned_urls_expire_in_15_minutes(env):
    url = s3u.presign_get(env.deps.s3, "bwr-runs", "runs/x/bundle.tar.gz")
    put = s3u.presign_put(env.deps.s3, "bwr-runs", "runs/x/agents/a.json")
    assert "runs/x/bundle.tar.gz" in url and "Expires=" in url and "Signature" in put
    assert s3u.PRESIGN_S == 900
