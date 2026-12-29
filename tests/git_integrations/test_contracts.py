import pytest
from pydantic import ValidationError

from logwarden.git_integrations.contracts import GitAccount, GitRepositoryPage, GitRepositoryQuery
from logwarden.git_integrations.schemas import GitRepositoryMetadata


@pytest.mark.parametrize("changes", [
    {"external_id": 0}, {"external_id": True}, {"login": ""}, {"login": "a\nb"}, {"login": "a b"},
    {"token": "test-token"},
])
def test_account_exposes_only_valid_identity(changes):
    with pytest.raises(ValidationError) as error:
        GitAccount.model_validate({"external_id": 10, "login": "developer"} | changes)
    assert "test-token" not in str(error.value)


def test_repository_query_defaults_and_search():
    query = GitRepositoryQuery(search="  group/payments  ")
    assert query.model_dump() == {"search": "group/payments", "page": 1, "per_page": 25}


@pytest.mark.parametrize("arguments", [
    {"page": 0}, {"page": True}, {"page": 2**31}, {"per_page": 0}, {"per_page": 101},
    {"search": "   "}, {"search": "bad\nterm"}, {"search": "x" * 256}, {"url": "https://other.invalid"},
])
def test_repository_query_rejects_invalid_input(arguments):
    with pytest.raises(ValidationError):
        GitRepositoryQuery.model_validate(arguments)


def test_repository_page_is_bounded_and_uses_stable_ids():
    assert not GitRepositoryPage(items=(), has_more=False).items
    items = tuple(
        GitRepositoryMetadata.model_validate({
            "external_id": index, "full_path": f"team/project-{index}", "visibility": "private",
        })
        for index in range(1, 102)
    )
    assert GitRepositoryPage(items=items[:100], has_more=True).has_more
    with pytest.raises(ValidationError):
        GitRepositoryPage(items=items, has_more=False)
    renamed = items[0].model_copy(update={"full_path": "team/renamed"})
    with pytest.raises(ValidationError, match="Duplicate repository"):
        GitRepositoryPage(items=(items[0], renamed), has_more=False)
