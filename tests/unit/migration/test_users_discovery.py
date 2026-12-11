"""Tests for user discovery and selection."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import click
import pytest
import questionary

from slcli.migration.users.client import Policy, User
from slcli.migration.users.discovery import discover_user_candidates
from slcli.migration.users.models import UserToMigrate
from slcli.migration.users.select import select_users
from slcli.migration.workspaces import WorkspaceMapping
from tests.e2e import test_migration_users_e2e as users_e2e
from tests.unit.migration.users_test_helpers import make_mapping, make_policies, make_source_user


def test_select_users_aligns_columns_and_preserves_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Names, emails, and workspaces align even for wide characters and missing values."""
    lab1, lab2 = make_mapping().workspaces
    candidates = [
        UserToMigrate(
            user=User(id="a", type="user", first_name="Alice", email="a@x"),
            workspaces=(lab1,),
        ),
        UserToMigrate(
            user=User(id="b", type="user", first_name="\u674e", email="long@example.test"),
            workspaces=(lab2,),
        ),
        UserToMigrate(user=User(id="c", type="user"), workspaces=(lab1, lab2)),
        UserToMigrate(
            user=User(id="d", type="user", first_name="\U0001f469\u200d\U0001f4bb", email="d@x"),
            workspaces=(lab1,),
        ),
    ]
    checkbox = MagicMock(return_value=SimpleNamespace(ask=lambda: [candidates[0], candidates[2]]))
    monkeypatch.setattr("slcli.migration.users.select.questionary.checkbox", checkbox)

    selected = select_users(candidates)

    choices = checkbox.call_args.kwargs["choices"]
    assert isinstance(choices[0], questionary.Separator)
    assert choices[0].title == f"  NAME{' ' * 2}  EMAIL{' ' * 13}  WORKSPACES"
    assert [choice.title for choice in choices[1:]] == [
        f"Alice   a@x{' ' * 17}Lab1",
        f"\u674e{' ' * 6}long@example.test   New Lab2",
        f"{' ' * 28}Lab1, New Lab2",
        f"\U0001f469\u200d\U0001f4bb{' ' * 4}d@x{' ' * 17}Lab1",
    ]
    assert [choice.value for choice in choices[1:]] == candidates
    assert all(choice.checked for choice in choices[1:])
    assert selected == [candidates[0], candidates[2]]


def test_select_users_aligns_headers_with_short_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """Column headers do not overflow columns containing short or missing values."""
    candidate = UserToMigrate(
        user=User(id="a", type="user", first_name="A"), workspaces=make_mapping().workspaces[:1]
    )
    checkbox = MagicMock(return_value=SimpleNamespace(ask=lambda: [candidate]))
    monkeypatch.setattr("slcli.migration.users.select.questionary.checkbox", checkbox)

    select_users([candidate])

    header, choice = checkbox.call_args.kwargs["choices"]
    assert header.title == "  NAME  EMAIL  WORKSPACES"
    assert choice.title == f"A{' ' * 12}Lab1"


def test_select_users_returns_checked_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Selected checkbox values are returned, while unchecked users are excluded."""
    lab1 = make_mapping().workspaces[0]
    candidates = [
        UserToMigrate(user=User(id="a", type="user", email="a@x"), workspaces=(lab1,)),
        UserToMigrate(user=User(id="b", type="user", email="b@x"), workspaces=(lab1,)),
    ]
    monkeypatch.setattr(
        "slcli.migration.users.select.questionary.checkbox",
        lambda *_args, **_kwargs: SimpleNamespace(ask=lambda: [candidates[1]]),
    )

    assert select_users(candidates) == [candidates[1]]


def test_select_users_cancellation_aborts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancelling the checkbox aborts rather than selecting no users."""
    candidate = UserToMigrate(user=make_source_user(), workspaces=make_mapping().workspaces)
    monkeypatch.setattr(
        "slcli.migration.users.select.questionary.checkbox",
        lambda *_args, **_kwargs: SimpleNamespace(ask=lambda: None),
    )

    with pytest.raises(click.Abort):
        select_users([candidate])


def test_discover_user_candidates_maps_template_policies_and_super_user() -> None:
    """Only mapped template workspaces and all Super User workspaces are eligible."""
    mapping = make_mapping()
    users = [
        User(id="mapped", type="user", first_name="Alex", policies=["policy-1"]),
        User(id="super", type="user", first_name="Blair", policies=["super-user"]),
        User(id="out-of-scope", type="user", policies=["outside"]),
        User(id="service", type="service", policies=["policy-1"]),
    ]
    policies = [
        Policy(
            id="policy-1",
            name="Lab1 Contributor",
            template_id="template",
            workspace="source-lab1",
        ),
        Policy(id="outside", name="Outside", template_id="template", workspace="not-mapped"),
        Policy(id="super-user", name="Super User", built_in=True),
    ]

    candidates = discover_user_candidates(users, policies, mapping)

    assert [
        (candidate.user.id, [w.destination_name for w in candidate.workspaces])
        for candidate in candidates
    ] == [
        ("mapped", ["Lab1"]),
        ("super", ["Lab1", "New Lab2"]),
    ]


def test_discover_user_candidates_includes_multiple_super_users() -> None:
    """Every Super User is eligible for all selected workspaces."""
    users = [
        User(id="super-1", type="user", policies=["super-user"]),
        User(id="super-2", type="user", policies=["super-user"]),
        User(id="service", type="service", policies=["super-user"]),
    ]
    policies = [Policy(id="super-user", name="Super User", built_in=True)]
    mapping = make_mapping()

    candidates = discover_user_candidates(users, policies, mapping)

    assert {candidate.user.id: candidate.workspaces for candidate in candidates} == {
        "super-1": mapping.workspaces,
        "super-2": mapping.workspaces,
    }
    assert users_e2e._verify_super_users_exist(users, policies) == {"super-1", "super-2"}


def test_discover_user_candidates_excludes_special_email_but_keeps_missing_emails() -> None:
    """A '-' email excludes special users, not users needing an email prompt."""
    users = [
        User(id="special-super", type="user", email="-", policies=["super-user"]),
        User(id="special-mapped", type="user", email=" - "),
        User(id="missing", type="user", email=None, policies=["super-user"]),
        User(id="blank", type="user", email="  ", policies=["super-user"]),
        User(id="normal", type="user", email="user@example.com", policies=["super-user"]),
    ]
    policies = [Policy(id="super-user", name="Super User", built_in=True)]

    candidates = discover_user_candidates(users, policies, make_mapping())

    assert {candidate.user.id for candidate in candidates} == {"missing", "blank", "normal"}


@pytest.mark.parametrize("count", [0, 2])
def test_discover_user_candidates_requires_exactly_one_super_user_policy(count: int) -> None:
    """Discovery rejects missing or ambiguous built-in Super User policies."""
    policies = [
        Policy(id=f"super-{index}", name="Super User", built_in=True) for index in range(count)
    ]

    with pytest.raises(ValueError, match=f"Expected exactly one super user policy, found {count}"):
        discover_user_candidates([], policies, make_mapping())


def test_discover_user_candidates_handles_policy_iterators_and_preserves_workspace_order() -> None:
    """Super User and workspace policies retain the workspace mapping order."""
    mapping = make_mapping()
    users = [
        User(id="super", type="user", policies=["super-user", "policy-1"]),
        User(id="mapped", type="user", policies=["policy-1"]),
    ]
    policies = iter(
        [
            Policy(id="super-user", name="Super User", built_in=True),
            Policy(
                id="policy-1",
                name="Lab1",
                template_id="template",
                workspace="source-lab1",
            ),
        ]
    )

    candidates = discover_user_candidates(users, policies, mapping)

    assert {candidate.user.id: candidate.workspaces for candidate in candidates} == {
        "super": mapping.workspaces,
        "mapped": mapping.workspaces[:1],
    }


def test_discover_user_candidates_passed_empty_mapping_discovers_no_users() -> None:
    """An empty workspace migration cannot select any users."""
    assert discover_user_candidates([make_source_user()], make_policies(), WorkspaceMapping()) == []
