from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gabarit import pipeline, review
from gabarit._shared import ModelProfile
from gabarit.sessions import SessionJournal


ROLE_ROUTING_TABLE: dict[str, object] = {
    "profiles": {
        "reviewer-commit": {"model": "commit-model", "thinking": "medium"},
        "reviewer-pr": {"model": "composition-model", "thinking": "high"},
        "rework": {"model": "developer", "thinking": "high"},
        "mechanical": {"model": "mechanical-model", "thinking": "off"},
    },
    "review": {
        "commit_profile": "reviewer-commit",
        "composition_profile": "reviewer-pr",
        "mechanical_profile": "mechanical",
        "hard_labels": ["area:kernel"],
        "hard_path_patterns": ["src/domain/*"],
        "mechanical_path_patterns": ["docs/*", "*.md"],
    },
    "rework": {"profile": "rework"},
}

LEGACY_ROUTING_TABLE: dict[str, object] = {
    "profiles": {
        "core": {"model": "large", "thinking": "high"},
        "mechanical": {"model": "small", "thinking": "off"},
    },
    "review": {
        "core_profile": "core",
        "mechanical_profile": "mechanical",
        "mechanical_path_patterns": ["docs/*"],
    },
}


class RoleRoutingTests(unittest.TestCase):
    """Role routing keeps the review gate independent and backward compatible."""

    def test_commit_and_composition_profiles_are_distinct(self) -> None:
        commit = review.resolve_reviewer_profile(
            label_names=set(),
            paths=["src/application/service.py"],
            routing_table=ROLE_ROUTING_TABLE,
        )
        composition = review.resolve_reviewer_profile(
            label_names=set(),
            paths=["src/application/service.py"],
            routing_table=ROLE_ROUTING_TABLE,
            role="pr",
        )
        self.assertEqual(
            commit,
            ModelProfile(name="reviewer-commit", model="commit-model", thinking="medium"),
        )
        self.assertEqual(
            composition,
            ModelProfile(name="reviewer-pr", model="composition-model", thinking="high"),
        )

    def test_legacy_core_profile_is_the_fallback_for_both_roles(self) -> None:
        roles: tuple[review.ReviewerRole, ...] = ("commit", "pr")
        for role in roles:
            with self.subTest(role=role):
                profile = review.resolve_reviewer_profile(
                    label_names=set(),
                    paths=["src/application/service.py"],
                    routing_table=LEGACY_ROUTING_TABLE,
                    role=role,
                )
                self.assertEqual(
                    profile,
                    ModelProfile(name="core", model="large", thinking="high"),
                )

    def test_mechanical_surface_selects_the_cheap_profile_for_both_roles(self) -> None:
        roles: tuple[review.ReviewerRole, ...] = ("commit", "pr")
        for role in roles:
            with self.subTest(role=role):
                profile = review.resolve_reviewer_profile(
                    label_names=set(),
                    paths=["docs/rules.md"],
                    routing_table=ROLE_ROUTING_TABLE,
                    role=role,
                )
                self.assertEqual(
                    profile,
                    ModelProfile(name="mechanical", model="mechanical-model", thinking="off"),
                )

    def test_hard_surface_never_downgrades_to_mechanical(self) -> None:
        profile = review.resolve_reviewer_profile(
            label_names={"area:kernel"},
            paths=["docs/rules.md"],
            routing_table=ROLE_ROUTING_TABLE,
            role="pr",
        )
        self.assertEqual(
            profile,
            ModelProfile(name="reviewer-pr", model="composition-model", thinking="high"),
        )

    def test_reviewer_model_override_wins_for_both_roles(self) -> None:
        roles: tuple[review.ReviewerRole, ...] = ("commit", "pr")
        with (
            patch.object(review, "load_routing_table", return_value=ROLE_ROUTING_TABLE),
            patch.object(review, "touched_paths", return_value=["src/application/service.py"]),
            patch.object(review.session, "load_model_name", return_value="human-override"),
        ):
            for role in roles:
                with self.subTest(role=role):
                    self.assertEqual(
                        review.resolve_reviewer_model(
                            pull_request={"labels": []},
                            base_ref="daily",
                            role=role,
                        ),
                        ("human-override", "REVIEWER_MODEL override"),
                    )

    def test_both_reviewer_models_reach_the_report_comment_and_context(self) -> None:
        report = review.ReviewReportContext(
            commit_reviews=[],
            goal_findings=[],
            composition_findings=[],
            refused_findings=[],
            reviewer_model="commit-model",
            profile_note="reviewer-commit",
            pull_request_number=225,
            head_sha="abc123",
            walk_base_sha="0" * 40,
            composition_reviewer_model="composition-model",
            composition_profile_note="reviewer-pr",
        )
        comment = review.render_review_comment(report=report)
        self.assertIn("Reviewer model: `commit-model`", comment)
        self.assertIn("Composition reviewer model: `composition-model`", comment)
        self.assertIn("(profile: reviewer-commit)", comment)
        self.assertIn("(profile: reviewer-pr)", comment)
        payload = review.render_report_payload(
            commit_reviews=[],
            goal_findings=[],
            composition_findings=[],
            refused_findings=[],
            reviewer_model="commit-model",
            pull_request_number=225,
            head_sha="abc123",
            composition_reviewer_model="composition-model",
        )
        self.assertEqual(payload["reviewer_model"], "commit-model")
        self.assertEqual(payload["composition_reviewer_model"], "composition-model")
        with tempfile.TemporaryDirectory() as directory:
            review_directory = Path(directory)
            review.write_review_context(
                pull_request_number=225,
                head_sha="abc123",
                reviewer_model="commit-model",
                review_directory=review_directory,
                composition_reviewer_model="composition-model",
            )
            context = json.loads((review_directory / "review-context.json").read_text())
        self.assertEqual(context["reviewer_model"], "commit-model")
        self.assertEqual(context["composition_reviewer_model"], "composition-model")

    def test_rework_route_is_optional_and_uses_its_named_profile(self) -> None:
        with patch.object(pipeline, "load_routing_table", return_value=ROLE_ROUTING_TABLE):
            route = pipeline.resolve_rework_route()
        self.assertEqual(
            route,
            ModelProfile(name="rework", model="developer", thinking="high"),
        )
        with patch.object(pipeline, "load_routing_table", return_value=LEGACY_ROUTING_TABLE):
            self.assertIsNone(pipeline.resolve_rework_route())

    def test_rework_route_is_passed_to_the_developer_session(self) -> None:
        route = ModelProfile(name="rework", model="developer", thinking="high")
        captured: dict[str, object] = {}

        def fake_session(**keyword_arguments: object) -> tuple[int, int, None]:
            captured.update(keyword_arguments)
            return 0, 0, None

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template_path = root / "rework-session.md"
            template_path.write_text("Contract.\n\n{{pull_request}}\n", encoding="utf-8")
            with (
                patch.object(pipeline, "REPOSITORY_ROOT", root),
                patch.object(pipeline, "resolve_rework_route", return_value=route),
                patch.object(pipeline.sessions, "run_developer_session", fake_session),
            ):
                exit_code = pipeline.spawn_rework_session(
                    pull_request={
                        "title": "Role routing",
                        "body": "Route rework by role.",
                        "head": {"ref": "feat/225-role-routing"},
                    },
                    pr_number=225,
                    cycle_index=1,
                    journal=SessionJournal(log_file=root / "pipeline.log"),
                    heartbeat_seconds=0,
                    template_path=template_path,
                )
        self.assertEqual(exit_code, 0)
        self.assertIs(captured["route"], route)


if __name__ == "__main__":
    unittest.main()
