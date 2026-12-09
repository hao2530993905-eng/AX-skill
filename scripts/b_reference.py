"""Bind the original Gold tools to the verified existing B."""
import readiness
from benchmark_harness.core import require
from benchmark_harness.macos import app_identity


def context(project):
    bound = readiness.binding(project)
    cfg = readiness.config(project)
    identity = app_identity(cfg["reference"])
    require(identity["app_sha256"] == bound["fingerprints"]["reference_b"]["app_sha256"], "B 在检查期间发生变化")
    return bound, identity


def assert_gold_binding(gold, bound, identity):
    require(gold.manifest.get("project_binding") == bound, "Gold 与当前 B 锁版不一致，请 reset-reference 并重新验证")
    recorded = gold.manifest.get("reference_b") or {}
    require(recorded.get("app_sha256") == identity["app_sha256"] and recorded.get("bundle_id") == identity["bundle_id"],
            "Gold 的 B 构建不一致，请 reset-reference 并重新验证")
