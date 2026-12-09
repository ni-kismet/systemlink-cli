"""Tests for user migration and review."""

from typing import List, Optional, Set
from unittest.mock import MagicMock

import click
import pytest
import requests
from click.testing import CliRunner
from hypothesis import given, strategies as st

from slcli.migration.users.client import (
    AuthMapping,
    AuthMappingSelector,
    Policy,
    User,
)
from slcli.migration.users.migration import _plan_user_migrations, apply_user_migrations
from slcli.migration.users.models import UserMigrationSelections, UserToMigrate
from slcli.migration.users.select_task import select_users_task
from slcli.migration.workspaces import MappedWorkspace
from tests.unit.migration.users_test_helpers import (
    FakeClient,
    make_mapping,
    patch_clients,
    make_policies,
    perform_review,
    run_migration,
    make_source_user,
    prefect_results as _prefect_results,
)

prefect_results = _prefect_results


@given(
    requested=st.lists(st.integers(min_value=0, max_value=5), max_size=20),
    granted=st.sets(st.integers(min_value=0, max_value=7)),
    policy_granted=st.sets(st.integers(min_value=0, max_value=7)),
    superuser=st.booleans(),
)
def test_generated_user_access_plan_adds_only_missing_unique_grants(
    requested: List[int], granted: Set[int], policy_granted: Set[int], superuser: bool
) -> None:
    """Overlapping grants and many-to-one mappings never duplicate or broaden access."""
    selection = UserToMigrate(
        user=User(id="source-user", email=" Alex@example.com "),
        workspaces=tuple(
            MappedWorkspace(
                source_name=f"Source-{index}",
                source_id=f"source-{index}",
                destination_name=f"Destination-{workspace}",
                destination_id=f"destination-{workspace}",
            )
            for index, workspace in enumerate(requested)
        ),
    )
    existing = User(
        id="destination-user",
        email="alex@EXAMPLE.COM",
        policies=[
            *(f"policy-{workspace}" for workspace in policy_granted),
            *(["super"] if superuser else []),
        ],
    )
    policies = [
        Policy(
            id=f"policy-{workspace}",
            name="Restricted",
            template_id="restricted-template",
            workspace=f"destination-{workspace}",
        )
        for workspace in range(8)
    ] + [Policy(id="super", name="Super User", built_in=True)]
    grants = [
        AuthMapping(
            type="user-id",
            selector=AuthMappingSelector(key="user-id", value=existing.id),
            workspace=f"destination-{workspace}",
        )
        for workspace in granted
    ] + [
        AuthMapping(
            type="user-id",
            selector=AuthMappingSelector(key="user-id", value="unrelated-user"),
            workspace=f"destination-{workspace}",
        )
        for workspace in set(requested)
    ]

    [task] = _plan_user_migrations([selection], [existing], grants, policies)

    expected = (
        [] if superuser else sorted(set(requested) - granted - policy_granted, key=requested.index)
    )
    assert task.existing_user_id == existing.id
    assert [workspace.destination_id for workspace in task.workspaces] == [
        f"destination-{workspace}" for workspace in expected
    ]
    grants.extend(
        AuthMapping(
            type="user-id",
            selector=AuthMappingSelector(key="user-id", value=existing.id),
            workspace=workspace.destination_id,
        )
        for workspace in task.workspaces
    )
    [retried] = _plan_user_migrations([selection], [existing], grants, policies)
    assert retried.workspaces == ()


def test_existing_destination_user_is_reused_and_only_missing_mappings_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case-insensitive email matches preserve the user and add only missing access."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient(
        [
            User(
                id="destination-user",
                type="user",
                email="alex@EXAMPLE.com",
                first_name="Keep",
            )
        ],
        mappings=[
            AuthMapping(
                type="user-id",
                selector=AuthMappingSelector(key="user-id", value="destination-user"),
                workspace="destination-lab1",
            )
        ],
    )

    migrated = run_migration(monkeypatch, source, destination, ["source-user"])

    assert migrated == 1
    assert source.user_query_options == [False]
    assert destination.user_query_options == [True]
    assert destination.created_users == []
    assert destination.created_mappings == [
        ("destination-user", "destination-lab2", "collaborator-template")
    ]


def test_new_destination_user_gets_source_metadata_and_all_workspace_mappings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """New users receive source metadata and an auth-mapping for every workspace."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient([])

    migrated = run_migration(monkeypatch, source, destination, ["source-user"])

    assert migrated == 1
    assert destination.created_users == [make_source_user()]
    assert destination.created_mappings == [
        ("created-user", "destination-lab1", "collaborator-template"),
        ("created-user", "destination-lab2", "collaborator-template"),
    ]


def test_source_wildcard_workspace_policy_grants_no_additional_destination_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-Super User wildcard policy neither adds access nor makes a user eligible."""
    wildcard_only = User(id="wildcard-only", email="wildcard@example.com", policies=["wildcard"])
    mixed = make_source_user().model_copy(update={"policies": ["policy-1", "wildcard"]})
    source = FakeClient(
        [wildcard_only, mixed],
        make_policies()
        + [
            Policy(
                id="wildcard",
                name="Wildcard",
                template_id="source-template",
                workspace="*",
            )
        ],
    )
    destination = FakeClient([])

    migrated = run_migration(monkeypatch, source, destination, ["wildcard-only", mixed.id])

    assert migrated == 1
    assert destination.created_users == [mixed]
    assert destination.created_mappings == [
        ("created-user", "destination-lab1", "collaborator-template")
    ]


def test_pending_destination_user_is_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pending email match must not be recreated or have its record changed."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient(
        [
            User.model_validate(
                {
                    "id": "pending-user",
                    "type": "user",
                    "email": "alex@example.com",
                    "status": "pending",
                }
            )
        ]
    )

    migrated = run_migration(monkeypatch, source, destination, ["source-user"])

    assert migrated == 1
    assert destination.user_query_options == [True]
    assert destination.created_users == []
    assert destination.created_mappings == [
        ("pending-user", "destination-lab1", "collaborator-template"),
        ("pending-user", "destination-lab2", "collaborator-template"),
    ]


def test_reapplied_review_reuses_created_user_and_adds_only_missing_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-applying a persisted review reuses the created user and writes only missing grants."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient([])
    create_mapping = destination.create_auth_mapping

    def fail_second_mapping(user_id: str, workspace_id: str, template_id: str) -> None:
        if workspace_id == "destination-lab2":
            raise requests.ConnectionError("interrupted")
        create_mapping(user_id, workspace_id, template_id)

    monkeypatch.setattr(destination, "create_auth_mapping", fail_second_mapping)
    review = perform_review(monkeypatch, source, destination, ["source-user"])
    with pytest.raises(requests.ConnectionError):
        apply_user_migrations("destination", review)

    monkeypatch.setattr(destination, "create_auth_mapping", create_mapping)
    apply_user_migrations("destination", review)

    assert destination.created_users == [make_source_user()]
    assert destination.created_mappings == [
        ("created-user", "destination-lab1", "collaborator-template"),
        ("created-user", "destination-lab2", "collaborator-template"),
    ]


def test_review_is_persisted_and_reused_across_flow_runs(
    monkeypatch: pytest.MonkeyPatch, prefect_results: None
) -> None:
    """The reviewed users are a Prefect result, so the same inputs never re-query or re-prompt."""
    source = FakeClient([make_source_user().model_copy(update={"email": None})], make_policies())
    destination = FakeClient([])
    prompt = MagicMock(side_effect=["invalid", "supplied@example.com"])
    monkeypatch.setattr(
        "slcli.migration.users.select.click.prompt",
        prompt,
    )
    patch_clients(monkeypatch, source, destination, ["source-user"])

    first = select_users_task("source", make_mapping())
    monkeypatch.setattr(
        "slcli.migration.users.select_task.select_users",
        lambda *_args: pytest.fail("A persisted review must not be repeated"),
    )
    second = select_users_task("source", make_mapping())

    assert second == first
    assert [user.user.id for user in first.users] == ["source-user"]
    assert first.users[0].user.email == "supplied@example.com"
    assert prompt.call_count == 2
    assert source.user_query_options == [False]


def test_duplicate_review_can_be_corrected_after_resume(
    monkeypatch: pytest.MonkeyPatch, prefect_results: None
) -> None:
    """A failed duplicate review is not cached; a corrected review is cached."""
    first = make_source_user()
    second = first.model_copy(update={"id": "second-user", "email": None})
    source = FakeClient([first, second], make_policies())
    patch_clients(monkeypatch, source, FakeClient([]), [first.id, second.id])
    prompt = MagicMock(side_effect=[" alex@EXAMPLE.com ", "other@example.com"])
    monkeypatch.setattr("slcli.migration.users.select.click.prompt", prompt)

    with pytest.raises(click.ClickException, match="Multiple selected source users"):
        select_users_task("source", make_mapping())

    corrected = select_users_task("source", make_mapping())
    assert {user.user.email for user in corrected.users} == {
        "Alex@example.com",
        "other@example.com",
    }
    assert select_users_task("source", make_mapping()) == corrected
    assert prompt.call_count == 2
    assert source.user_query_options == [False, False]


@pytest.mark.parametrize(
    ("first_email", "second_email"),
    [
        ("Alex@example.com", " alex@EXAMPLE.com "),
        ("STRASSE@example.com", "stra\u00dfe@example.com"),
    ],
)
def test_review_rejects_normalized_duplicate_source_emails(
    monkeypatch: pytest.MonkeyPatch, first_email: str, second_email: str
) -> None:
    """Review rejects duplicate source emails irrespective of whitespace and case."""
    first = make_source_user().model_copy(update={"email": first_email})
    second = first.model_copy(update={"id": "second-user", "email": second_email})
    source = FakeClient([first, second], make_policies())
    patch_clients(monkeypatch, source, FakeClient([]), [first.id, second.id])

    with pytest.raises(click.ClickException, match="Multiple selected source users"):
        select_users_task.fn("source", make_mapping())


def test_user_review_rejects_duplicate_source_ids() -> None:
    """A persisted review cannot describe the same source user twice."""
    reviewed = UserToMigrate(user=make_source_user(), workspaces=())

    with pytest.raises(ValueError, match="duplicate source IDs"):
        UserMigrationSelections(users=[reviewed, reviewed])


def test_resume_reconciles_user_created_before_lost_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user created before a lost response is found by email rather than recreated."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient([])
    create_user = destination.create_user

    def create_then_fail(user: User) -> str:
        create_user(user)
        raise requests.ConnectionError("response lost")

    monkeypatch.setattr(destination, "create_user", create_then_fail)
    review = perform_review(monkeypatch, source, destination, ["source-user"])
    with pytest.raises(requests.ConnectionError):
        apply_user_migrations("destination", review)
    monkeypatch.setattr(destination, "create_user", create_user)
    apply_user_migrations("destination", review)
    assert len(destination.created_users) == 1
    assert len(destination.created_mappings) == 2


def test_resume_reconciles_grant_created_before_lost_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful grant with a lost response is found even if user lookup lags."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient([])
    create_mapping = destination.create_auth_mapping

    def create_then_fail(user_id: str, workspace_id: str, template_id: str) -> None:
        create_mapping(user_id, workspace_id, template_id)
        raise requests.ConnectionError("response lost")

    monkeypatch.setattr(destination, "create_auth_mapping", create_then_fail)
    review = perform_review(monkeypatch, source, destination, ["source-user"])
    with pytest.raises(requests.ConnectionError):
        apply_user_migrations("destination", review)
    monkeypatch.setattr(destination, "create_auth_mapping", create_mapping)
    apply_user_migrations("destination", review)
    assert destination.created_mappings == [
        ("created-user", "destination-lab1", "collaborator-template"),
        ("created-user", "destination-lab2", "collaborator-template"),
    ]


@pytest.mark.parametrize(
    ("existing", "already_mapped"), [(False, False), (True, False), (True, True)]
)
def test_shared_destination_gets_only_one_user_mapping(
    monkeypatch: pytest.MonkeyPatch, existing: bool, already_mapped: bool
) -> None:
    """Multiple source workspaces mapping to one destination produce one grant."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient(
        ([User(id="existing-user", type="user", email="alex@example.com")] if existing else []),
        mappings=(
            [
                AuthMapping(
                    type="user-id",
                    selector=AuthMappingSelector(key="user-id", value="existing-user"),
                    workspace="shared",
                )
            ]
            if already_mapped
            else []
        ),
    )
    shared = make_mapping().model_copy(
        update={
            "workspaces": tuple(
                workspace.model_copy(update={"destination_id": "shared"})
                for workspace in make_mapping().workspaces
            )
        }
    )
    migrated = run_migration(monkeypatch, source, destination, ["source-user"], mapping=shared)

    assert migrated == 1
    assert destination.created_mappings == (
        []
        if already_mapped
        else [("existing-user" if existing else "created-user", "shared", "collaborator-template")]
    )


def test_blank_missing_email_skips_user_without_destination_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing email left blank omits that user from execution."""
    source = FakeClient([make_source_user().model_copy(update={"email": None})], make_policies())
    destination = FakeClient([])
    monkeypatch.setattr("slcli.migration.users.select.click.prompt", lambda *_args, **_kwargs: "")

    migrated = run_migration(monkeypatch, source, destination, ["source-user"])

    assert migrated == 0
    assert destination.user_query_options == []
    assert destination.created_users == []
    assert destination.created_mappings == []


def test_selection_persists_only_users_with_resolved_emails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skipping one missing email retains the other selected user."""
    missing = make_source_user().model_copy(update={"email": None})
    retained = make_source_user().model_copy(update={"id": "retained"})
    source = FakeClient([missing, retained], make_policies())
    destination = FakeClient([])
    patch_clients(monkeypatch, source, destination, [])
    monkeypatch.setattr(
        "slcli.migration.users.select_task.select_users", lambda candidates: candidates
    )
    monkeypatch.setattr("slcli.migration.users.select.click.prompt", lambda *_args, **_kwargs: "")

    selections = select_users_task.fn("source", make_mapping())

    assert [user.user.id for user in selections.users] == ["retained"]


def test_selection_drops_user_when_missing_email_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skipping the only missing email persists an empty selection."""
    missing = make_source_user().model_copy(update={"email": None})
    source = FakeClient([missing], make_policies())
    patch_clients(monkeypatch, source, FakeClient([]), [])
    monkeypatch.setattr(
        "slcli.migration.users.select_task.select_users", lambda candidates: candidates
    )
    monkeypatch.setattr("slcli.migration.users.select.click.prompt", lambda *_args, **_kwargs: "")

    assert select_users_task.fn("source", make_mapping()).users == []


def test_selection_persists_supplied_email(monkeypatch: pytest.MonkeyPatch) -> None:
    """A supplied email is normalized and saved with the selected user."""
    missing = make_source_user().model_copy(update={"email": None})
    source = FakeClient([missing], make_policies())
    patch_clients(monkeypatch, source, FakeClient([]), [])
    monkeypatch.setattr(
        "slcli.migration.users.select_task.select_users", lambda candidates: candidates
    )
    monkeypatch.setattr(
        "slcli.migration.users.select.click.prompt",
        lambda *_args, **_kwargs: " supplied@example.com ",
    )

    selections = select_users_task.fn("source", make_mapping())

    assert len(selections.users) == 1
    assert selections.users[0].user.email == "supplied@example.com"
    assert missing.email is None


@pytest.mark.parametrize(
    ("inputs", "expected_email"),
    [
        ("invalid\nmissing@domain\n valid@example.com \n", "valid@example.com"),
        ("invalid\n   \n", None),
        ("invalid\n\n", None),
    ],
)
def test_missing_email_prompt_retries_or_skips(
    monkeypatch: pytest.MonkeyPatch, inputs: str, expected_email: Optional[str]
) -> None:
    """Invalid entries re-prompt before the selection is returned; blank still skips."""
    missing = make_source_user().model_copy(update={"email": None})
    source = FakeClient([missing], make_policies())
    patch_clients(monkeypatch, source, FakeClient([]), [])
    monkeypatch.setattr(
        "slcli.migration.users.select_task.select_users", lambda candidates: candidates
    )
    selections: List[UserMigrationSelections] = []

    @click.command()
    def review() -> None:
        selections.append(select_users_task.fn("source", make_mapping()))

    result = CliRunner().invoke(review, input=inputs)

    assert result.exit_code == 0, result.output
    assert "Invalid email format. Please try again." in result.output
    assert [user.user.email for user in selections[0].users] == (
        [expected_email] if expected_email else []
    )


def test_existing_destination_grants_use_destination_user_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An existing destination grant is not recreated when user IDs differ."""
    source = FakeClient([], make_policies())
    destination = FakeClient(
        [User(id="destination-user", type="user", email="Alex@example.com")],
        mappings=[
            AuthMapping(
                type="user-id",
                selector=AuthMappingSelector(key="user-id", value="destination-user"),
                workspace="destination-lab1",
            )
        ],
    )
    patch_clients(monkeypatch, source, destination, [])
    selections = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces)]
    )

    assert apply_user_migrations("destination", selections) == 1
    assert destination.created_users == []
    assert destination.created_mappings == [
        ("destination-user", "destination-lab2", "collaborator-template")
    ]


def test_destination_workspace_policy_prevents_duplicate_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A user's existing workspace policy is preserved without adding a broader role."""
    destination = FakeClient(
        [
            User(
                id="destination-user",
                email="alex@example.com",
                policies=["restricted", "other-workspace", "not-a-workspace-policy"],
            )
        ],
        policies=[
            Policy(
                id="restricted",
                name="Restricted",
                template_id="restricted-template",
                workspace="destination-lab1",
            ),
            Policy(
                id="other-workspace",
                name="Other",
                template_id="template",
                workspace="unrelated",
            ),
            Policy(
                id="not-a-workspace-policy",
                name="Unrelated",
                workspace="destination-lab2",
            ),
        ],
    )
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    selections = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces)]
    )

    assert apply_user_migrations("destination", selections) == 1
    assert destination.created_users == []
    assert destination.created_mappings == [
        ("destination-user", "destination-lab2", "collaborator-template")
    ]


def test_destination_super_user_needs_no_workspace_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The built-in Super User policy already grants every destination workspace."""
    destination = FakeClient(
        [User(id="destination-user", email="alex@example.com", policies=["super"])],
        policies=[Policy(id="super", name="Super User", built_in=True)],
    )
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    selections = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces)]
    )

    assert apply_user_migrations("destination", selections) == 1
    assert destination.created_users == []
    assert destination.created_mappings == []


def test_destination_policy_query_failure_prevents_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed policy lookup must not lead to an unintended grant."""
    destination = FakeClient([])
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    monkeypatch.setattr(
        destination, "query_policies", MagicMock(side_effect=requests.ConnectionError("failed"))
    )
    selections = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces)]
    )

    with pytest.raises(requests.ConnectionError, match="failed"):
        apply_user_migrations("destination", selections)
    assert destination.created_users == []
    assert destination.created_mappings == []


@pytest.mark.parametrize(
    ("source_email", "destination_email"),
    [
        ("Alex@example.com", " alex@EXAMPLE.com "),
        (" STRASSE@example.com ", "stra\u00dfe@example.com"),
    ],
)
def test_destination_email_match_ignores_case_and_whitespace(
    monkeypatch: pytest.MonkeyPatch, source_email: str, destination_email: str
) -> None:
    """A differently formatted destination email still identifies the existing user."""
    destination = FakeClient([User(id="destination-user", type="user", email=destination_email)])
    patch_clients(monkeypatch, FakeClient([], make_policies()), destination, [])
    selections = UserMigrationSelections(
        users=[
            UserToMigrate(
                user=make_source_user().model_copy(update={"email": source_email}),
                workspaces=make_mapping().workspaces,
            )
        ]
    )

    assert apply_user_migrations("destination", selections) == 1
    assert destination.created_users == []
    assert destination.created_mappings == [
        ("destination-user", "destination-lab1", "collaborator-template"),
        ("destination-user", "destination-lab2", "collaborator-template"),
    ]


@pytest.mark.parametrize("second_email", ["Alex@example.com", " alex@EXAMPLE.com "])
def test_ambiguous_destination_email_skips_only_matching_user(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], second_email: str
) -> None:
    """Ambiguous matches are skipped; uniquely matched and new users still migrate."""
    destination = FakeClient(
        [
            User(id="duplicate-1", type="user", email="Alex@example.com"),
            User(id="duplicate-2", type="user", email=second_email),
            User(id="unique", type="user", email="unique@example.com"),
        ]
    )
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    selections = UserMigrationSelections(
        users=[
            UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces),
            UserToMigrate(
                user=make_source_user().model_copy(
                    update={"id": "unique-source", "email": "unique@example.com"}
                ),
                workspaces=make_mapping().workspaces[:1],
            ),
            UserToMigrate(
                user=make_source_user().model_copy(
                    update={"id": "new-source", "email": "new@example.com"}
                ),
                workspaces=make_mapping().workspaces[:1],
            ),
        ]
    )

    assert apply_user_migrations("destination", selections) == 2
    assert [user.email for user in destination.created_users] == ["new@example.com"]
    assert destination.created_mappings == [
        ("unique", "destination-lab1", "collaborator-template"),
        ("created-user", "destination-lab1", "collaborator-template"),
    ]
    assert "Skipping user 'Alex@example.com'" in capsys.readouterr().err


def test_unrelated_duplicate_destination_emails_do_not_block_migration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Duplicates unrelated to selected users neither block migration nor warn."""
    destination = FakeClient(
        [
            User(id="duplicate-1", type="user", email="other@example.com"),
            User(id="duplicate-2", type="user", email=" OTHER@example.com "),
            User(id="existing", type="user", email="alex@example.com"),
        ]
    )
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    selections = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces[:1])]
    )

    assert apply_user_migrations("destination", selections) == 1
    assert destination.created_users == []
    assert destination.created_mappings == [
        ("existing", "destination-lab1", "collaborator-template")
    ]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("existing", [False, True])
def test_duplicate_selected_source_emails_abort_before_writes(
    monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    """Ambiguous source identities abort before any user or grant is created."""
    destination = FakeClient([User(id="existing", email="alex@example.com")] if existing else [])
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    selections = UserMigrationSelections(
        users=[
            UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces[:1]),
            UserToMigrate(
                user=make_source_user().model_copy(
                    update={"id": "second-source", "email": " alex@EXAMPLE.com "}
                ),
                workspaces=make_mapping().workspaces[1:],
            ),
            UserToMigrate(
                user=make_source_user().model_copy(
                    update={"id": "unique-source", "email": "unique@example.com"}
                ),
                workspaces=make_mapping().workspaces[:1],
            ),
        ]
    )

    with pytest.raises(click.ClickException, match="Multiple selected source users"):
        apply_user_migrations("destination", selections)
    assert destination.created_users == []
    assert destination.created_mappings == []


@pytest.mark.parametrize("email", [None, "", "   ", "-"])
def test_destination_users_without_usable_email_do_not_block_migration(
    monkeypatch: pytest.MonkeyPatch, email: Optional[str]
) -> None:
    """Unmatchable destination accounts do not prevent matching or creating other users."""
    destination = FakeClient(
        [User(id="unmatchable", email=email), User(id="existing", email="alex@example.com")]
    )
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    selections = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces[:1])]
    )

    assert apply_user_migrations("destination", selections) == 1
    assert destination.created_users == []
    assert destination.created_mappings == [
        ("existing", "destination-lab1", "collaborator-template")
    ]


def test_destination_service_account_is_not_an_email_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Service accounts do not introduce ambiguous matches for human users."""
    destination = FakeClient(
        [
            User(id="service", type="service", email="alex@example.com"),
            User(id="existing", email="alex@example.com"),
        ]
    )
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    selections = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces[:1])]
    )

    assert apply_user_migrations("destination", selections) == 1
    assert destination.created_users == []
    assert destination.created_mappings == [
        ("existing", "destination-lab1", "collaborator-template")
    ]


def test_all_ambiguous_users_are_skipped_without_writes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An entirely ambiguous selection requires no destination writes or template."""
    destination = FakeClient(
        [
            User(id="duplicate-1", type="user", email="alex@example.com"),
            User(id="duplicate-2", type="user", email="alex@example.com"),
        ],
        template_id=None,
    )
    patch_clients(monkeypatch, FakeClient([]), destination, [])
    selections = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces)]
    )

    assert apply_user_migrations("destination", selections) == 0
    assert destination.created_users == []
    assert destination.created_mappings == []
    assert "Skipping user 'Alex@example.com'" in capsys.readouterr().err


def test_deselected_user_is_not_migrated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unchecking an eligible source user excludes it from destination writes."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient([])

    migrated = run_migration(monkeypatch, source, destination, [])

    assert migrated == 0
    assert destination.created_users == []
    assert destination.created_mappings == []


def test_missing_collaborator_template_aborts_before_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing Collaborator template leaves the destination unchanged."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient([], template_id=None)

    with pytest.raises(click.Abort):
        run_migration(monkeypatch, source, destination, ["source-user"])

    assert destination.created_users == []
    assert destination.created_mappings == []
