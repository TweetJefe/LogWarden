import pytest
from pydantic import ValidationError

from logwarden.git_integrations.enums import GitProviderType
from logwarden.git_integrations.schemas import GitConnectionCreate, GitConnectionUpdate, GitRepositoryMetadata


@pytest.mark.parametrize(("provider", "url"), [("github", "https://github.com"), ("gitlab", "https://gitlab.com")])
def test_cloud_connection_defaults(provider, url):
    data = GitConnectionCreate.model_validate({"name": "  Team  ", "provider_type": provider})
    assert data.name == "Team" and data.is_enabled
    assert data.provider_type is GitProviderType(provider) and data.base_url == url


def test_self_hosted_gitlab_preserves_port_and_installation_path():
    data = GitConnectionCreate(
        name="Company", provider_type=GitProviderType.GITLAB, base_url="https://GIT.example.org:8443/Team/gitlab/",
    )
    assert data.base_url == "https://git.example.org:8443/Team/gitlab"
    assert GitConnectionCreate.model_validate(data.model_dump()) == data


@pytest.mark.parametrize("changes", [
    {"name": "  "}, {"name": "team\nprod"}, {"provider_type": "local"}, {"is_enabled": "false"},
    {"provider_type": "github", "base_url": "https://git.example.org"},
    {"base_url": "http://git.example.org"}, {"base_url": "https:///git.example.org"},
    {"base_url": "https://name:hidden-key@git.example.org"}, {"base_url": "https://git.example.org/?token=hidden-key"},
    {"base_url": "https://git.example.org/#hidden-key"}, {"base_url": "https://git.example.org/group/../repo"},
    {"base_url": "https://git.example.org/%2e%2e"}, {"token": "hidden-key"},
])
def test_invalid_connection_does_not_echo_secrets(changes):
    with pytest.raises(ValidationError) as error:
        GitConnectionCreate.model_validate({"name": "Team", "provider_type": "gitlab"} | changes)
    assert "hidden-key" not in str(error.value)


@pytest.mark.parametrize("patch", [
    {}, {"name": None}, {"is_enabled": None}, {"base_url": "https://other.invalid"}, {"provider_type": "gitlab"},
])
def test_connection_update_cannot_clear_fields_or_retarget_repositories(patch):
    with pytest.raises(ValidationError):
        GitConnectionUpdate.model_validate(patch)


def test_disabling_connection_preserves_omitted_fields():
    assert GitConnectionUpdate(is_enabled=False).model_dump(exclude_unset=True) == {"is_enabled": False}


@pytest.mark.parametrize("changes", [
    {"external_id": 0}, {"external_id": True}, {"external_id": 2**63}, {"visibility": "unknown"},
    {"full_path": "app"}, {"full_path": "group/../app"}, {"full_path": "owner/.Git"},
    {"full_path": "group//app"}, {"full_path": "https://git.example.org/org/repo"},
    {"default_branch": "-all"}, {"default_branch": "a..b"}, {"default_branch": "main\n"},
    {"default_branch": "feature/.hidden"}, {"default_branch": "test.lock"}, {"default_branch": "branch:dev"},
])
def test_invalid_repository_metadata(changes):
    with pytest.raises(ValidationError):
        GitRepositoryMetadata.model_validate({
            "external_id": 12, "full_path": "team/app", "visibility": "private",
        } | changes)
