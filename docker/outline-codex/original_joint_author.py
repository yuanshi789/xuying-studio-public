"""Protocol-only candidate for a joint original-video identity/body response.

This module is NOT connected to Workflow or AutonomousWorkflow. It makes no
model calls, performs no persistence and grants no factual approval. Free
protocol tests cannot establish extraction quality or a speed improvement.

Keep the two complete existing protocols inside one envelope. Validate every
identity ledger and its actual source references before examining bodies. A
successful decode returns only unreviewed drafts; out-of-range lengths remain
explicit repair work. Independent factual review, stop-safe full-response
persistence, recovery and the final core/Excel gates require later integration.
"""
from __future__ import annotations

from copy import deepcopy
import math

from compact_evidence import CompactIdentityEvidence, identity_batch_schema
import validation as v


PROTOCOL_VERSION = "original-joint-author-protocol-v1"
WIRE_KIND = "original_identity_body_batch"
MAX_BATCH_SIZE = 4


def joint_author_schema() -> dict:
    """Reuse both full schemas, with identity's existing short-ID transport."""
    return v.obj({
        "kind": {"const": WIRE_KIND},
        "identityBatch": identity_batch_schema(),
        "bodyBatch": v.schema("body_batch"),
    })


def _validate_request(episodes, durations, tolerance):
    # These values are program-owned inputs, not model claims. Match the
    # workflow's tolerance range without changing its default 10% requirement.
    if (not isinstance(episodes, list) or not 1 <= len(episodes) <= MAX_BATCH_SIZE
            or any(type(number) is not int or number < 1 for number in episodes)
            or len(set(episodes)) != len(episodes)):
        raise v.InvalidOutput("联合作者批次须为1至4个不重复的正整数集号")
    if not isinstance(durations, dict):
        raise v.InvalidOutput("联合作者缺少实际视频时长索引")
    for episode in episodes:
        seconds = durations.get(episode)
        if (type(seconds) not in (int, float) or not math.isfinite(seconds)
                or seconds <= 0):
            raise v.InvalidOutput("联合作者每集须有实际的正数有限视频时长")
    if type(tolerance) is not int or not 0 <= tolerance <= 99:
        raise v.InvalidOutput("联合作者字数容差须为0至99的整数")


def decode_joint_author(value: dict, *, episodes: list[int], durations: dict[int, float],
                        evidence: v.EvidenceBook, tolerance: int = 10) -> dict:
    """Decode all identities first, then return a complete unreviewed batch.

    Any malformed ledger, citation or body raises before any result is exposed.
    Length-only defects do not discard valid ledgers or complete drafts: the
    returned repair whitelist identifies each episode+field. It is not a pass.
    Source files are only read by the existing evidence validators. The caller
    must persist the complete original response with its own source/version
    binding and SHA before per-episode writes; this helper does not do so.
    """
    _validate_request(episodes, durations, tolerance)
    # Deliberately check only the envelope here. A recursive joint-schema
    # conform would inspect the body before the full identity source gate.
    if (not isinstance(value, dict)
            or set(value) != {"kind", "identityBatch", "bodyBatch"}
            or value["kind"] != WIRE_KIND):
        raise v.InvalidOutput("联合作者响应须完整且仅含kind、identityBatch、bodyBatch")
    wire = deepcopy(value)
    registry = CompactIdentityEvidence(evidence, episodes=episodes)
    identity_batch = registry.decode_batch(wire["identityBatch"])
    # Short IDs are restored to the actual path/SHA/episode/time/pointer/quote
    # before the original whole-batch identity and temporal validators run.
    identity_batch = v.identity_batch(identity_batch, episodes, durations, evidence)

    body_batch = wire["bodyBatch"]
    v.conform(body_batch, v.schema("body_batch"))
    if [row["episode"] for row in body_batch["episodes"]] != episodes:
        raise v.InvalidOutput("联合正文批次必须按输入顺序完整返回，禁止重复、遗漏或改号")
    for row in body_batch["episodes"]:
        v.body(row, row["episode"])
    repairs = v.body_length_repairs(body_batch, tolerance)
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "classification": "unreviewed_body_batch",
        "identityBatch": identity_batch,
        "bodyBatch": body_batch,
        "lengthStatus": "requires_length_repair" if repairs else "lengths_in_range",
        "lengthRepairs": repairs,
    }
