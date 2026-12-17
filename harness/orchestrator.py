"""Harness / orchestrator: the deterministic controller of the agent team.

Owns the stage state machine, handoffs, retries, the revision-loop bound,
checkpoints, and recovery. Agents return artifacts; only the harness routes them
and only the harness may publish.

Stages: PLAN -> COLLECT -> COMPUTE -> DEBATE (bull vs bear) -> DD (due diligence)
        -> TRACK (management credibility) -> WHATIF (假设分支) -> DRAFT -> REVIEW
        -> DECIDE -> (revise loop back to DRAFT, at most MAX_REVISIONS) -> GATES -> PUBLISH
"""

import json
import os
import time
import traceback

from harness.llm_client import get_client
from harness.quality_gates import run_gates

MAX_REVISIONS = 2          # hard bound enforced here, not by the agents
AGENT_RETRIES = 1          # retry a failed agent call once before halting
STAGES = ["PLAN", "COLLECT", "COMPUTE", "DEBATE", "DD", "TRACK", "WHATIF", "DRAFT",
          "REVIEW", "DECIDE", "GATES", "PUBLISH"]


class HaltError(Exception):
    """Recoverable halt: fix the cause and re-run with --resume."""


class Orchestrator:
    def __init__(self, ticker: str, data_path: str, state_dir: str = "state",
                 outputs_dir: str = "outputs", resume: bool = False):
        self.ticker = ticker
        self.data_path = data_path
        self.state_dir = state_dir
        self.outputs_dir = outputs_dir
        self.checkpoint_path = os.path.join(state_dir, "checkpoint.json")
        self.log_path = os.path.join(state_dir, "run.log")
        os.makedirs(state_dir, exist_ok=True)
        os.makedirs(outputs_dir, exist_ok=True)
        self.client = get_client()
        self.state = {"completed": [], "artifacts": {}, "revision_count": 0}
        if resume and os.path.exists(self.checkpoint_path):
            with open(self.checkpoint_path, encoding="utf-8") as fh:
                self.state = json.load(fh)
            self.log(f"RESUMED from checkpoint; completed stages: {self.state['completed']}")
        elif resume:
            self.log("RESUME requested but no checkpoint found; starting fresh")

    # ------------------------------------------------------------------ #
    def log(self, msg: str):
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        print(line)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def checkpoint(self, stage: str):
        if stage not in self.state["completed"]:
            self.state["completed"].append(stage)
        with open(self.checkpoint_path, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, ensure_ascii=False, indent=2)
        self.log(f"checkpoint after {stage}")

    def done(self, stage: str) -> bool:
        return stage in self.state["completed"]

    def call_agent(self, role: str, payload: dict) -> dict:
        """Call an agent with bounded retry. Agents never see control flow."""
        for attempt in range(1 + AGENT_RETRIES):
            try:
                self.log(f"agent call: {role} (attempt {attempt + 1})")
                return self.client.complete(role, payload)
            except Exception as e:  # noqa: BLE001 - harness boundary
                self.log(f"agent {role} failed: {e}")
                if attempt == AGENT_RETRIES:
                    raise HaltError(f"agent {role} failed after {1 + AGENT_RETRIES} attempts") from e
        raise HaltError("unreachable")

    # ------------------------------------------------------------------ #
    def run(self) -> str:
        with open(self.data_path, encoding="utf-8") as fh:
            data_pack = json.load(fh)
        art = self.state["artifacts"]

        # PLAN -------------------------------------------------------------
        if not self.done("PLAN"):
            art["plan"] = self.call_agent("research_director", {
                "customer_request": f"DeepDive coverage of {self.ticker}",
                "ticker": self.ticker,
                "data_pack_schema": "3y financials + market fields",
            })
            self.checkpoint("PLAN")

        # COLLECT ----------------------------------------------------------
        if not self.done("COLLECT"):
            validation = self.call_agent("data_collector", {
                "data_pack": data_pack, "research_plan": art["plan"]})
            art["validation"] = validation
            if not validation["valid"]:
                # do NOT checkpoint a failed stage: --resume must re-run it
                raise HaltError("data pack invalid: " + "; ".join(validation["issues"]))
            self.checkpoint("COLLECT")

        # COMPUTE ----------------------------------------------------------
        if not self.done("COMPUTE"):
            quant = self.call_agent("quant_analyst", {
                "data_pack": data_pack, "metric_list": art["plan"]["metrics"]})
            art["metrics"] = quant["metrics"]
            art["calc_trace"] = quant["calc_trace"]
            if quant.get("unavailable"):
                self.log("unavailable metrics: " + "; ".join(quant["unavailable"]))
            self.checkpoint("COMPUTE")

        # DEBATE (bull vs bear) -----------------------------------------------
        if not self.done("DEBATE"):
            bull = self.call_agent("bull", {
                "data_pack": data_pack, "metrics": art["metrics"]})
            bear = self.call_agent("bear", {
                "data_pack": data_pack, "metrics": art["metrics"]})
            art["debate"] = {"bull": bull, "bear": bear}
            self.log("debate: bull vs bear cases produced")
            self.checkpoint("DEBATE")

        # DD (action-oriented due diligence) -----------------------------------
        if not self.done("DD"):
            dd = self.call_agent("due_diligence", {
                "competitors": data_pack.get("competitors", {}),
                "metrics": art["metrics"], "data_pack": data_pack})
            art["due_diligence"] = dd
            self.log(f"due_diligence: {len(dd.get('anomalies', []))} anomalies, "
                     f"{len(dd.get('watchlist', []))} watchlist items")
            self.checkpoint("DD")

        # TRACK (management credibility: scorecard + avoidance radar) ---------
        if not self.done("TRACK"):
            track = self.call_agent("management_tracker", {
                "track_record": data_pack.get("management_track_record", {}),
                "earnings_calls": data_pack.get("earnings_calls", {})})
            art["management_track"] = track
            sc = track.get("scorecard", {})
            self.log(f"management_tracker: credibility {sc.get('credibility_score')}, "
                     f"conservatism {sc.get('conservatism_score')}, "
                     f"{len(track.get('avoidance_radar', {}).get('shifts', []))} tone shifts")
            self.checkpoint("TRACK")

        # WHATIF (假设分支: interactive branch model + static Diff fallback) -----
        if not self.done("WHATIF"):
            whatif = self.call_agent("what_if_analyst", {
                "data_pack": data_pack, "metrics": art["metrics"]})
            art["what_if"] = whatif
            model = whatif.get("model", {})
            self.log(f"what_if: {len(model.get('knobs', []))} knobs, "
                     f"{len(model.get('scenarios', []))} scenarios, "
                     f"fingerprint {model.get('meta', {}).get('fingerprint', 'n/a')}")
            self.checkpoint("WHATIF")

        # DRAFT -> REVIEW -> DECIDE, bounded revision loop ------------------
        # These three stages re-run together on resume if not all completed.
        decision = None
        while not self.done("DECIDE") or (decision and decision["action"] == "revise"):
            if not self.done("DRAFT") or decision is not None:
                draft = self.call_agent("writer", {
                    "data_pack": data_pack,
                    "research_plan": art["plan"],
                    "metrics": art["metrics"],
                    "data_quality_notes": art["validation"]["notes"],
                    "debate": art.get("debate", {}),
                    "due_diligence": art.get("due_diligence", {}),
                    "management_track": art.get("management_track", {}),
                    "what_if": art.get("what_if", {}),
                    "revision_count": self.state["revision_count"],
                    "revision_instructions": art.get("revision_instructions", ""),
                })
                art["draft"] = draft["draft"]
                self.log(f"writer note: {draft['writer_note']}")
                self.checkpoint("DRAFT")

            review = self.call_agent("reviewer", {
                "draft": art["draft"], "metrics": art["metrics"]})
            art["review"] = review
            self.log(f"reviewer: scores={review['scores']} recommendation={review['recommendation']}")
            self.checkpoint("REVIEW")

            gate_failures = run_gates(art["draft"], art["metrics"])
            decision = self.call_agent("editor_in_chief", {
                "draft": art["draft"], "review": review,
                "gate_failures": gate_failures,
                "revision_count": self.state["revision_count"],
            })
            art["decision"] = decision
            self.log(f"editor decision: {decision['action']}")

            if decision["action"] == "revise":
                if gate_failures:
                    self.log("gates failed: " + "; ".join(gate_failures))
                self.state["revision_count"] += 1
                if self.state["revision_count"] > MAX_REVISIONS:
                    # escalate to Owner without checkpointing DECIDE:
                    # after owner intervention, --resume re-runs the loop
                    raise HaltError(f"revision loop bound ({MAX_REVISIONS}) exceeded; "
                                    "escalating to Owner")
                art["revision_instructions"] = decision["instructions"]
                # force re-draft on next iteration
                self.state["completed"] = [s for s in self.state["completed"] if s != "DRAFT"]
                self.checkpoint("REVIEW")
                continue
            self.checkpoint("DECIDE")
            break

        # GATES (final, after editorial accept) ------------------------------
        if not self.done("GATES"):
            failures = run_gates(art["draft"], art["metrics"])
            art["gate_results"] = failures
            if failures:
                # do NOT checkpoint a failed stage: --resume must re-run it
                raise HaltError("quality gates failed at publish boundary: "
                                + "; ".join(failures))
            self.log("all quality gates passed")
            self.checkpoint("GATES")

        # PUBLISH -------------------------------------------------------------
        if not self.done("PUBLISH"):
            out_path = os.path.join(self.outputs_dir, f"report_{self.ticker}.md")
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write(art["draft"])
            art["output_path"] = out_path

            # Also publish the what-if model JSON next to the report and at the
            # project root, so whatif.html (and GitHub Pages) can load it.
            if art.get("what_if", {}).get("model"):
                import json as _json
                model = art["what_if"]["model"]
                for target in [os.path.join(self.outputs_dir, "whatif_model.json"),
                               "whatif_model.json"]:
                    with open(target, "w", encoding="utf-8") as fh:
                        _json.dump(model, fh, ensure_ascii=False, indent=2)
                self.log("published whatif_model.json")

            # BB 版结构化报告：report_data.json + report.html + report.pdf
            self._publish_bb_report(data_pack, art)

            self.checkpoint("PUBLISH")
            self.log(f"PUBLISHED {out_path}")

        return self.state["artifacts"]["output_path"]

    def _publish_bb_report(self, data_pack, art):
        """Build report_data.json (deterministic) and render BB HTML/PDF/MD.

        Uses report_builder + render_report. Never calls the LLM; wraps errors so
        a missing browser/renderer degrades gracefully to Markdown-only.
        """
        try:
            from harness.deterministic import report_builder as rb
            agents = {
                "debate": art.get("debate", {}),
                "due_diligence": art.get("due_diligence", {}),
                "management_track": art.get("management_track", {}),
                "what_if": art.get("what_if", {}),
            }
            report_data = rb.build_report_data(data_pack, art["metrics"], agents)
            data_path = os.path.join(self.outputs_dir, "report_data.json")
            import json as _json
            with open(data_path, "w", encoding="utf-8") as fh:
                _json.dump(report_data, fh, ensure_ascii=False, indent=2)

            # render HTML / PDF / MD via render_report
            import render_report as rr
            result = rr.render(data_path, self.outputs_dir, do_pdf=True, do_md=True)
            art["bb_report"] = {
                "report_data": data_path,
                "html": result["html"],
                "pdf": result["pdf"],
                "md": result["md"],
                "pdf_ok": result["pdf_ok"],
            }
            self.log(f"bb_report: html={os.path.basename(result['html'])} "
                     f"pdf={os.path.basename(result['pdf']) if result['pdf'] else 'n/a'} "
                     f"md={os.path.basename(result['md'])}")
        except Exception as e:  # noqa: BLE001 - degrade gracefully
            self.log(f"bb_report render skipped: {e}")


def run_pipeline(ticker: str, data_path: str, resume: bool = False) -> str:
    orch = Orchestrator(ticker, data_path, resume=resume)
    try:
        return orch.run()
    except HaltError as e:
        orch.log(f"HALTED (recoverable): {e}")
        raise
    except Exception as e:  # noqa: BLE001 - last-resort audit trail
        orch.log("UNEXPECTED ERROR:\n" + traceback.format_exc())
        raise HaltError(str(e)) from e
