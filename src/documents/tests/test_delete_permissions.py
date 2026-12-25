"""
Object-level delete permissions, see PAPERLESS_DELETE_PERMISSIONS_ENABLED.

Whoever may delete an object may also change and view it. Unless delete
permissions are enabled they can't be granted, and existing grants don't count.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING
from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from guardian.shortcuts import get_perms

from documents import bulk_edit
from documents.data_models import ConsumableDocument
from documents.data_models import DocumentMetadataOverrides
from documents.data_models import DocumentSource
from documents.models import Document
from documents.models import SavedView
from documents.models import Tag
from documents.models import Workflow
from documents.models import WorkflowAction
from documents.models import WorkflowTrigger
from documents.permissions import PERMISSION_ACTIONS
from documents.permissions import delete_permissions_enabled
from documents.permissions import get_permission_grantees
from documents.permissions import has_document_operation_permissions
from documents.permissions import set_permissions_for_objects
from documents.signals.handlers import run_workflows
from paperless.models import ApplicationConfiguration
from paperless_mail.tests.factories import MailAccountFactory
from paperless_testing.factories import CorrespondentFactory
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import DocumentTypeFactory
from paperless_testing.factories import StoragePathFactory
from paperless_testing.factories import TagFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_all_global
from paperless_testing.permissions import grant_global

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from django.contrib.auth.models import User
    from django.db.models import Model
    from factory.django import DjangoModelFactory
    from pytest_django.fixtures import Settings
    from rest_framework.test import APIClient

    from documents.permissions import PermissionAction

pytestmark = pytest.mark.django_db

ALL = {"view_document", "change_document", "delete_document"}


@pytest.fixture
def _enabled(settings: Settings) -> None:
    settings.DELETE_PERMISSIONS_ENABLED = True


@pytest.fixture(params=[True, False], ids=["enabled", "disabled"])
def enabled(request: pytest.FixtureRequest, settings: Settings) -> bool:
    """Runs the test with delete permissions enabled and disabled."""
    settings.DELETE_PERMISSIONS_ENABLED = request.param
    return request.param


@pytest.fixture
def owner() -> User:
    user = UserFactory(username="owner")
    grant_all_global(user)
    return user


@pytest.fixture
def user() -> User:
    """Has every global permission, so that object permissions decide."""
    user = UserFactory(username="user")
    grant_all_global(user)
    return user


def share(obj: Model, target: User | Group, action: PermissionAction) -> None:
    """Grant target the action on obj, with everything that includes."""
    set_permissions_for_objects(
        {
            action: (
                {"groups": [target.pk]}
                if isinstance(target, Group)
                else {"users": [target.pk]}
            ),
        },
        type(obj),
        [obj.pk],
        merge=True,
    )


class TestGrantDeletePermissions:
    @pytest.mark.usefixtures("_enabled")
    @pytest.mark.parametrize("merge", [True, False])
    def test_delete_includes_change_and_view(self, user: User, *, merge: bool) -> None:
        """
        GIVEN:
            - A user, a group and a document neither has permissions for
        WHEN:
            - Only the delete permission is granted to both
        THEN:
            - Both may also change and view the document
        """
        group = Group.objects.create(name="group")
        document = DocumentFactory()

        set_permissions_for_objects(
            {"delete": {"users": [user.pk], "groups": [group.pk]}},
            Document,
            [document.pk],
            merge=merge,
        )

        assert set(get_perms(user, document)) == ALL
        assert set(get_perms(group, document)) == ALL

    @pytest.mark.parametrize(
        ("actions", "remaining"),
        [
            pytest.param(
                ("delete",),
                {"view_document", "change_document"},
                id="delete-revoked",
            ),
            pytest.param(("change",), {"view_document"}, id="change-revoked"),
            pytest.param(("view",), {"change_document"}, id="view-revoked"),
            pytest.param(("view", "change"), set(), id="view-and-change-revoked"),
        ],
    )
    def test_delete_does_not_outlive_change_and_view(
        self,
        user: User,
        actions: tuple[PermissionAction, ...],
        remaining: set[str],
        *,
        enabled: bool,
    ) -> None:
        """
        GIVEN:
            - A document that a user and another one may delete
        WHEN:
            - Permissions are replaced by a list without the user, e.g. by a
              client that doesn't know about the delete permission
        THEN:
            - The user may no longer delete the document
            - A user who is still listed, or not part of the request, may
        """
        kept = UserFactory()
        group = Group.objects.create(name="group")
        document = DocumentFactory()
        for target in (user, kept, group):
            share(document, target, "delete")

        set_permissions_for_objects(
            {action: {"users": [kept.pk]} for action in actions},
            Document,
            [document.pk],
        )

        assert set(get_perms(user, document)) == remaining
        assert set(get_perms(kept, document)) == ALL
        assert set(get_perms(group, document)) == ALL

    @pytest.mark.parametrize(
        "actions",
        [("view", "change", "delete"), ("delete", "change", "view")],
    )
    def test_delete_grant_wins_in_any_order(
        self,
        user: User,
        actions: tuple[PermissionAction, ...],
    ) -> None:
        """
        GIVEN:
            - Permissions that only list a user for delete, in either order
        WHEN:
            - The permissions of a document are replaced by them
        THEN:
            - The user holds all three permissions
        """
        document = DocumentFactory()
        users: dict[PermissionAction, list[int]] = {
            "view": [],
            "change": [],
            "delete": [user.pk],
        }

        set_permissions_for_objects(
            {action: {"users": users[action]} for action in actions},
            Document,
            [document.pk],
        )

        assert set(get_perms(user, document)) == ALL


class TestDeletePermissionsApi:
    @pytest.mark.usefixtures("_enabled")
    def test_owner_grants_delete_permissions(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
    ) -> None:
        document = DocumentFactory(owner=owner)
        rest_api_client.force_authenticate(user=owner)

        response = rest_api_client.patch(
            f"/api/documents/{document.pk}/",
            {"set_permissions": {"delete": {"users": [user.pk], "groups": []}}},
            format="json",
        )

        assert response.status_code == HTTPStatus.OK
        grantees = {"users": [user.pk], "groups": []}
        assert response.data["permissions"] == {
            "view": grantees,
            "change": grantees,
            "delete": grantees,
        }

    def test_delete_permissions_are_unavailable_unless_enabled(
        self,
        rest_api_client: APIClient,
        settings: Settings,
        owner: User,
        user: User,
    ) -> None:
        """
        GIVEN:
            - Delete permissions are not enabled
            - A document and a tag with a delete grant that already exists
        WHEN:
            - The owner sets delete permissions, individually or in bulk
            - The owner retrieves the permissions
        THEN:
            - The requests are rejected
            - The delete grant is not part of the response, but still exists
        """
        settings.DELETE_PERMISSIONS_ENABLED = False
        document = DocumentFactory(owner=owner)
        tag = TagFactory(owner=owner)
        share(document, user, "delete")
        rest_api_client.force_authenticate(user=owner)
        permissions = {"delete": {"users": [user.pk], "groups": []}}

        for response in (
            rest_api_client.patch(
                f"/api/documents/{document.pk}/",
                {"set_permissions": permissions},
                format="json",
            ),
            rest_api_client.post(
                "/api/documents/bulk_edit/",
                {
                    "documents": [document.pk],
                    "method": "set_permissions",
                    "parameters": {"set_permissions": permissions},
                },
                format="json",
            ),
            rest_api_client.post(
                "/api/bulk_edit_objects/",
                {
                    "objects": [tag.pk],
                    "object_type": "tags",
                    "operation": "set_permissions",
                    "permissions": permissions,
                },
                format="json",
            ),
        ):
            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert b"Delete permissions are not enabled." in response.content

        response = rest_api_client.get(f"/api/documents/{document.pk}/?full_perms=true")

        assert set(response.data["permissions"]) == {"view", "change"}
        assert set(get_perms(user, document)) == ALL

    def test_configuration_takes_effect_immediately(
        self,
        rest_api_client: APIClient,
        settings: Settings,
        owner: User,
        user: User,
    ) -> None:
        """
        GIVEN:
            - A tag shared with delete permissions, which are not enabled
        WHEN:
            - They are enabled in the application configuration
        THEN:
            - The user interface is told so
            - The user can delete the tag
        """
        settings.DELETE_PERMISSIONS_ENABLED = False
        tag = TagFactory(owner=owner)
        share(tag, user, "delete")
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.get("/api/ui_settings/")
        assert response.data["settings"]["delete_permissions_enabled"] is False
        response = rest_api_client.delete(f"/api/tags/{tag.pk}/")
        assert response.status_code == HTTPStatus.FORBIDDEN

        config, _ = ApplicationConfiguration.objects.get_or_create()
        response = rest_api_client.patch(
            f"/api/config/{config.pk}/",
            {"delete_permissions_enabled": True},
            format="json",
        )
        assert response.status_code == HTTPStatus.OK

        response = rest_api_client.get("/api/ui_settings/")
        assert response.data["settings"]["delete_permissions_enabled"] is True
        response = rest_api_client.delete(f"/api/tags/{tag.pk}/")
        assert response.status_code == HTTPStatus.NO_CONTENT

    @pytest.mark.usefixtures("_enabled")
    def test_delete_permission_does_not_allow_changing_permissions(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
    ) -> None:
        document = DocumentFactory(owner=owner)
        share(document, user, "delete")
        rest_api_client.force_authenticate(user=user)

        for payload in (
            {"owner": user.pk},
            {"set_permissions": {"delete": {"users": [user.pk], "groups": []}}},
        ):
            response = rest_api_client.patch(
                f"/api/documents/{document.pk}/",
                payload,
                format="json",
            )
            assert response.status_code == HTTPStatus.FORBIDDEN


class TestUserCanDelete:
    @pytest.mark.parametrize("via_group", [False, True])
    def test_reported_in_lists_and_details(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        *,
        via_group: bool,
        enabled: bool,
    ) -> None:
        """
        GIVEN:
            - Documents of another user that the user may view, change or delete
            - A document of the user and one without an owner
        WHEN:
            - They are listed or retrieved
        THEN:
            - user_can_delete tells which ones can be deleted
        """
        target: User | Group = user
        if via_group:
            target = Group.objects.create(name="group")
            user.groups.add(target)
        documents = {
            "own": DocumentFactory(owner=user),
            "unowned": DocumentFactory(owner=None),
        }
        for action in PERMISSION_ACTIONS:
            documents[action] = DocumentFactory(owner=owner)
            share(documents[action], target, action)
        rest_api_client.force_authenticate(user=user)

        expected = {
            documents["view"].pk: (False, False),
            documents["change"].pk: (True, False),
            documents["delete"].pk: (True, enabled),
            documents["own"].pk: (True, True),
            documents["unowned"].pk: (True, True),
        }

        response = rest_api_client.get("/api/documents/")
        assert {
            result["id"]: (result["user_can_change"], result["user_can_delete"])
            for result in response.data["results"]
        } == expected
        for pk, flags in expected.items():
            data = rest_api_client.get(f"/api/documents/{pk}/").data
            assert (data["user_can_change"], data["user_can_delete"]) == flags

    def test_reported_in_search_results(
        self,
        rest_api_client: APIClient,
        searchable_document: Document,
        owner: User,
        user: User,
        *,
        enabled: bool,
    ) -> None:
        from documents.search import get_backend

        searchable_document.owner = owner
        searchable_document.save()
        share(searchable_document, user, "delete")
        get_backend().add_or_update(searchable_document)
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.get("/api/documents/?query=invoice")

        assert [r["user_can_delete"] for r in response.data["results"]] == [enabled]

    def test_reported_for_nested_tags(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        *,
        enabled: bool,
    ) -> None:
        """
        GIVEN:
            - A hierarchy of tags shared with different permissions
        WHEN:
            - Only the root tags are listed, as the user interface does
        THEN:
            - The permissions of the nested tags are reported as well
        """
        root = TagFactory(owner=owner)
        child = TagFactory(owner=owner, tn_parent=root)
        grandchild = TagFactory(owner=owner, tn_parent=child)
        share(root, user, "view")
        share(child, user, "delete")
        share(grandchild, user, "change")
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.get("/api/tags/?is_root=true")

        (root_data,) = response.data["results"]
        (child_data,) = root_data["children"]
        (grandchild_data,) = child_data["children"]
        assert [
            (tag["user_can_change"], tag["user_can_delete"])
            for tag in (root_data, child_data, grandchild_data)
        ] == [(False, False), (True, enabled), (True, False)]

    def test_superuser_can_always_delete(
        self,
        rest_api_client: APIClient,
        owner: User,
        *,
        enabled: bool,
    ) -> None:
        tag = TagFactory(owner=owner)
        rest_api_client.force_authenticate(user=UserFactory(superuser=True))

        response = rest_api_client.get(f"/api/tags/{tag.pk}/")
        assert response.data["user_can_delete"] is True
        response = rest_api_client.delete(f"/api/tags/{tag.pk}/")
        assert response.status_code == HTTPStatus.NO_CONTENT

    def test_not_part_of_full_permissions(
        self,
        rest_api_client: APIClient,
        owner: User,
    ) -> None:
        tag = TagFactory(owner=owner)
        rest_api_client.force_authenticate(user=owner)

        response = rest_api_client.get(f"/api/tags/{tag.pk}/?full_perms=true")

        assert "user_can_delete" not in response.data


class TestDeleteObjects:
    @pytest.mark.parametrize("action", ["view", "change", "delete"])
    @pytest.mark.parametrize(
        ("factory", "endpoint"),
        [
            pytest.param(DocumentFactory, "documents", id="document"),
            pytest.param(TagFactory, "tags", id="tag"),
            pytest.param(CorrespondentFactory, "correspondents", id="correspondent"),
            pytest.param(DocumentTypeFactory, "document_types", id="document_type"),
            pytest.param(StoragePathFactory, "storage_paths", id="storage_path"),
        ],
    )
    def test_single_object(
        self,
        rest_api_client: APIClient,
        _search_index: None,
        owner: User,
        user: User,
        factory: type[DjangoModelFactory[Any]],
        endpoint: str,
        action: PermissionAction,
        *,
        enabled: bool,
    ) -> None:
        obj = factory.create(owner=owner)
        share(obj, user, action)
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.delete(f"/api/{endpoint}/{obj.pk}/")

        allowed = enabled and action == "delete"
        assert response.status_code == (
            HTTPStatus.NO_CONTENT if allowed else HTTPStatus.FORBIDDEN
        )
        assert type(obj).objects.filter(pk=obj.pk).exists() is not allowed

    def test_saved_view(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        *,
        enabled: bool,
    ) -> None:
        view = SavedView.objects.create(name="view", owner=owner, sort_field="created")
        share(view, user, "delete")
        rest_api_client.force_authenticate(user=user)

        rest_api_client.delete(f"/api/saved_views/{view.pk}/")

        assert SavedView.objects.filter(pk=view.pk).exists() is not enabled

    @pytest.mark.usefixtures("_enabled")
    def test_object_without_view_permission_is_not_found(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
    ) -> None:
        document = DocumentFactory(owner=owner)
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.delete(f"/api/documents/{document.pk}/")

        assert response.status_code == HTTPStatus.NOT_FOUND

    @pytest.mark.usefixtures("_enabled")
    def test_global_delete_permission_is_still_required(
        self,
        rest_api_client: APIClient,
        owner: User,
    ) -> None:
        user = UserFactory()
        grant_global(user, "view_document", "change_document")
        document = DocumentFactory(owner=owner)
        share(document, user, "delete")
        rest_api_client.force_authenticate(user=user)

        for response in (
            rest_api_client.delete(f"/api/documents/{document.pk}/"),
            rest_api_client.post(
                "/api/documents/delete/",
                {"documents": [document.pk]},
                format="json",
            ),
        ):
            assert response.status_code == HTTPStatus.FORBIDDEN
        assert Document.objects.filter(pk=document.pk).exists()

    @pytest.mark.parametrize("selection", ["objects", "all"])
    def test_bulk_objects(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        selection: str,
        *,
        enabled: bool,
    ) -> None:
        """
        GIVEN:
            - A tag of the user and one that is shared with delete permissions
        WHEN:
            - Both are deleted in bulk, by their ids or by selecting all
        THEN:
            - Both are deleted if delete permissions are enabled
            - Otherwise the request is rejected or, when selecting all, limited
              to the tag of the user
        """
        own = TagFactory(owner=user)
        shared = TagFactory(owner=owner)
        share(shared, user, "delete")
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.post(
            "/api/bulk_edit_objects/",
            {
                "object_type": "tags",
                "operation": "delete",
                **(
                    {"objects": [own.pk, shared.pk]}
                    if selection == "objects"
                    else {"all": True}
                ),
            },
            format="json",
        )

        remaining = set(Tag.objects.values_list("pk", flat=True))
        if enabled:
            assert response.status_code == HTTPStatus.OK
            assert remaining == set()
        elif selection == "all":
            assert response.status_code == HTTPStatus.OK
            assert remaining == {shared.pk}
        else:
            assert response.status_code == HTTPStatus.FORBIDDEN
            assert remaining == {own.pk, shared.pk}

    @pytest.mark.usefixtures("_enabled")
    def test_bulk_set_permissions_still_requires_ownership(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
    ) -> None:
        tag = TagFactory(owner=owner)
        share(tag, user, "delete")
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.post(
            "/api/bulk_edit_objects/",
            {
                "objects": [tag.pk],
                "object_type": "tags",
                "operation": "set_permissions",
                "owner": user.pk,
            },
            format="json",
        )

        assert response.status_code == HTTPStatus.FORBIDDEN
        tag.refresh_from_db()
        assert tag.owner == owner


@pytest.mark.usefixtures("_search_index")
class TestDeleteDocuments:
    @pytest.mark.parametrize("action", ["change", "delete"])
    def test_version(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        action: PermissionAction,
        *,
        enabled: bool,
    ) -> None:
        root = DocumentFactory(owner=owner)
        version = DocumentFactory(root_document=root, version_index=1)
        share(root, user, action)
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.delete(
            f"/api/documents/{root.pk}/versions/{version.pk}/",
        )

        allowed = enabled and action == "delete"
        assert response.status_code == (
            HTTPStatus.OK if allowed else HTTPStatus.FORBIDDEN
        )
        assert Document.objects.filter(pk=version.pk).exists() is not allowed

    @pytest.mark.parametrize(
        ("method", "parameters", "allowed_action"),
        [
            pytest.param(bulk_edit.delete, {}, "delete", id="delete"),
            pytest.param(
                bulk_edit.merge,
                {"delete_originals": True},
                "delete",
                id="merge-and-delete",
            ),
            pytest.param(
                bulk_edit.split,
                {"delete_originals": True},
                "delete",
                id="split-and-delete",
            ),
            pytest.param(bulk_edit.merge, {}, "change", id="merge"),
            pytest.param(bulk_edit.set_permissions, {}, None, id="set_permissions"),
            pytest.param(bulk_edit.rotate, {}, None, id="rotate"),
            pytest.param(bulk_edit.delete_pages, {}, None, id="delete_pages"),
            pytest.param(bulk_edit.merge_as_versions, {}, None, id="merge_as_versions"),
            pytest.param(
                bulk_edit.edit_pdf,
                {"delete_original": True},
                None,
                id="edit_pdf-and-delete",
            ),
        ],
    )
    @pytest.mark.parametrize("action", ["change", "delete"])
    def test_operations(
        self,
        owner: User,
        user: User,
        method: Callable[..., str],
        parameters: dict[str, Any],
        allowed_action: PermissionAction | None,
        action: PermissionAction,
        *,
        enabled: bool,
    ) -> None:
        """
        GIVEN:
            - A document of the user and one shared to change or delete it
        WHEN:
            - Permissions for an operation on both of them are checked
        THEN:
            - Delete permissions allow the operations that move them to the trash
            - What was limited to the owner otherwise still is
        """
        own = DocumentFactory(owner=user)
        shared = DocumentFactory(owner=owner)
        share(shared, user, action)

        allowed = has_document_operation_permissions(
            user=user,
            documents=[own.pk, shared.pk],
            method=method,
            parameters=parameters,
        )

        assert allowed is (
            allowed_action == "change"
            or (allowed_action == "delete" and action == "delete" and enabled)
        )

    @pytest.mark.usefixtures("_enabled")
    def test_one_document_without_delete_permission_rejects_all(
        self,
        owner: User,
        user: User,
    ) -> None:
        deletable = DocumentFactory(owner=owner)
        changeable = DocumentFactory(owner=owner)
        share(deletable, user, "delete")
        share(changeable, user, "change")

        assert not has_document_operation_permissions(
            user=user,
            documents=[deletable.pk, changeable.pk],
            method=bulk_edit.delete,
            parameters={},
        )


@pytest.mark.usefixtures("_search_index")
class TestTrash:
    def test_lists_what_the_user_may_delete(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        *,
        enabled: bool,
    ) -> None:
        """
        GIVEN:
            - Trashed documents: one shared with change and one with delete
              permissions, one of another user, one of the user and a version
              of a document that is shared with delete permissions
        WHEN:
            - The user lists the trash
        THEN:
            - Only the ones that the user may delete are listed
        """
        changeable, deletable, private = DocumentFactory.create_batch(3, owner=owner)
        own = DocumentFactory(owner=user)
        root = DocumentFactory(owner=owner)
        version = DocumentFactory(root_document=root, version_index=1)
        share(changeable, user, "change")
        share(deletable, user, "delete")
        share(root, user, "delete")
        for document in (changeable, deletable, private, own, version):
            document.delete()
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.get("/api/trash/")

        assert {result["id"] for result in response.data["results"]} == (
            {deletable.pk, own.pk, version.pk} if enabled else {own.pk}
        )

    @pytest.mark.parametrize("action", ["restore", "empty"])
    def test_shared_document_can_only_be_restored(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        action: str,
        *,
        enabled: bool,
    ) -> None:
        document = DocumentFactory(owner=owner)
        share(document, user, "delete")
        document.delete()
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.post(
            "/api/trash/",
            {"documents": [document.pk], "action": action},
            format="json",
        )

        restored = enabled and action == "restore"
        assert response.status_code == (
            HTTPStatus.OK if restored else HTTPStatus.FORBIDDEN
        )
        assert Document.objects.filter(pk=document.pk).exists() is restored
        assert Document.deleted_objects.filter(pk=document.pk).exists() is not restored

    def test_version_can_only_be_deleted_permanently_by_owner_of_root(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        *,
        enabled: bool,
    ) -> None:
        root = DocumentFactory(owner=owner)
        version = DocumentFactory(root_document=root, version_index=1, owner=user)
        share(root, user, "delete")
        version.delete()

        for requester, expected in (
            (user, HTTPStatus.FORBIDDEN),
            (owner, HTTPStatus.OK),
        ):
            rest_api_client.force_authenticate(user=requester)
            response = rest_api_client.post(
                "/api/trash/",
                {"documents": [version.pk], "action": "empty"},
                format="json",
            )
            assert response.status_code == expected

        assert not Document.global_objects.filter(pk=version.pk).exists()

    def test_own_and_shared_documents_are_not_deleted_together(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        *,
        enabled: bool,
    ) -> None:
        shared = DocumentFactory(owner=owner)
        own = DocumentFactory(owner=user)
        share(shared, user, "delete")
        for document in (shared, own):
            document.delete()
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.post(
            "/api/trash/",
            {"documents": [shared.pk, own.pk], "action": "empty"},
            format="json",
        )

        assert response.status_code == HTTPStatus.FORBIDDEN
        assert Document.deleted_objects.count() == 2

    @pytest.mark.parametrize("explicit", [True, False])
    def test_superuser_can_permanently_delete_everything(
        self,
        rest_api_client: APIClient,
        admin_user: User,
        owner: User,
        *,
        enabled: bool,
        explicit: bool,
    ) -> None:
        document = DocumentFactory(owner=owner)
        document.delete()
        rest_api_client.force_authenticate(user=admin_user)

        response = rest_api_client.post(
            "/api/trash/",
            {"action": "empty"} | ({"documents": [document.pk]} if explicit else {}),
            format="json",
        )

        assert response.status_code == HTTPStatus.OK
        assert not Document.global_objects.exists()

    def test_empty_only_deletes_own_documents(
        self,
        rest_api_client: APIClient,
        owner: User,
        user: User,
        *,
        enabled: bool,
    ) -> None:
        changeable = DocumentFactory(owner=owner)
        deletable = DocumentFactory(owner=owner)
        own = DocumentFactory(owner=user)
        unowned = DocumentFactory(owner=None)
        share(changeable, user, "change")
        share(deletable, user, "delete")
        for document in (changeable, deletable, own, unowned):
            document.delete()
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.post(
            "/api/trash/",
            {"action": "empty"},
            format="json",
        )

        assert response.status_code == HTTPStatus.OK
        assert set(Document.deleted_objects.values_list("pk", flat=True)) == {
            changeable.pk,
            deletable.pk,
        }


class TestWorkflows:
    @pytest.fixture
    def group(self) -> Group:
        return Group.objects.create(name="group")

    @staticmethod
    def create_workflow(
        trigger_type: WorkflowTrigger.WorkflowTriggerType,
        *actions: WorkflowAction,
    ) -> Workflow:
        workflow = Workflow.objects.create(name="workflow")
        workflow.triggers.add(
            WorkflowTrigger.objects.create(type=trigger_type, filter_filename="*"),
        )
        workflow.actions.add(*actions)
        return workflow

    def test_assign_to_existing_document(self, user: User, group: Group) -> None:
        document = DocumentFactory()
        action = WorkflowAction.objects.create()
        action.assign_delete_users.add(user)
        action.assign_delete_groups.add(group)
        self.create_workflow(
            WorkflowTrigger.WorkflowTriggerType.DOCUMENT_ADDED,
            action,
        )

        run_workflows(WorkflowTrigger.WorkflowTriggerType.DOCUMENT_ADDED, document)

        assert set(get_perms(user, document)) == ALL
        assert set(get_perms(group, document)) == ALL

    @pytest.mark.parametrize(
        ("removed", "remaining"),
        [
            ("delete", {"view_document", "change_document"}),
            ("change", {"view_document"}),
            ("view", {"change_document"}),
            ("all", set()),
        ],
    )
    def test_remove_from_existing_document(
        self,
        user: User,
        group: Group,
        removed: str,
        remaining: set[str],
    ) -> None:
        """
        GIVEN:
            - A document that a user and a group may delete
        WHEN:
            - A workflow removes one of their permissions, or all of them
        THEN:
            - Neither may still delete the document
        """
        document = DocumentFactory()
        share(document, user, "delete")
        share(document, group, "delete")
        action = WorkflowAction.objects.create(
            type=WorkflowAction.WorkflowActionType.REMOVAL,
            remove_all_permissions=removed == "all",
        )
        if removed != "all":
            getattr(action, f"remove_{removed}_users").add(user)
            getattr(action, f"remove_{removed}_groups").add(group)
        self.create_workflow(
            WorkflowTrigger.WorkflowTriggerType.DOCUMENT_ADDED,
            action,
        )

        run_workflows(WorkflowTrigger.WorkflowTriggerType.DOCUMENT_ADDED, document)

        assert set(get_perms(user, document)) == remaining
        assert set(get_perms(group, document)) == remaining

    @pytest.mark.parametrize(
        ("removed", "expected"),
        [
            (None, (True, True)),
            ("delete", (False, False)),
            ("change", (False, False)),
            ("view", (False, False)),
            ("all", (False, False)),
        ],
    )
    def test_overrides_while_consuming(
        self,
        user: User,
        group: Group,
        simple_digital_pdf_file: Path,
        removed: str | None,
        expected: tuple[bool, bool],
    ) -> None:
        """
        GIVEN:
            - A workflow that assigns delete permissions to a user and a group
              when consumption starts, on top of the overrides
            - Optionally, a second action that removes a permission again
        WHEN:
            - Consumption of a document starts
        THEN:
            - The overrides grant the delete permissions, unless removed
        """
        other = UserFactory()
        assign = WorkflowAction.objects.create(order=0)
        assign.assign_delete_users.add(user)
        assign.assign_delete_groups.add(group)
        actions = [assign]
        if removed is not None:
            remove = WorkflowAction.objects.create(
                order=1,
                type=WorkflowAction.WorkflowActionType.REMOVAL,
                remove_all_permissions=removed == "all",
            )
            if removed != "all":
                getattr(remove, f"remove_{removed}_users").add(user)
                getattr(remove, f"remove_{removed}_groups").add(group)
            actions.append(remove)
        self.create_workflow(
            WorkflowTrigger.WorkflowTriggerType.CONSUMPTION,
            *actions,
        )

        overrides = DocumentMetadataOverrides(delete_users=[other.pk])
        run_workflows(
            WorkflowTrigger.WorkflowTriggerType.CONSUMPTION,
            ConsumableDocument(
                source=DocumentSource.ConsumeFolder,
                original_file=simple_digital_pdf_file,
            ),
            overrides=overrides,
        )

        assert (
            user.pk in (overrides.delete_users or []),
            group.pk in (overrides.delete_groups or []),
        ) == expected
        assert (other.pk in (overrides.delete_users or [])) is (removed != "all")

    def test_api_round_trip(
        self,
        rest_api_client: APIClient,
        user: User,
        group: Group,
    ) -> None:
        rest_api_client.force_authenticate(user=user)

        response = rest_api_client.post(
            "/api/workflows/",
            {
                "name": "Workflow",
                "triggers": [
                    {"type": WorkflowTrigger.WorkflowTriggerType.DOCUMENT_ADDED},
                ],
                "actions": [
                    {
                        "type": WorkflowAction.WorkflowActionType.ASSIGNMENT,
                        "assign_delete_users": [user.pk],
                        "assign_delete_groups": [group.pk],
                    },
                    {
                        "type": WorkflowAction.WorkflowActionType.REMOVAL,
                        "remove_delete_users": [user.pk],
                        "remove_delete_groups": [group.pk],
                    },
                ],
            },
            format="json",
        )

        assert response.status_code == HTTPStatus.CREATED
        assign, remove = response.data["actions"]
        assert assign["assign_delete_users"] == [user.pk]
        assert assign["assign_delete_groups"] == [group.pk]
        assert remove["remove_delete_users"] == [user.pk]
        assert remove["remove_delete_groups"] == [group.pk]


class TestDocumentMetadataOverrides:
    def test_from_document_keeps_delete_grants(
        self,
        user: User,
        *,
        enabled: bool,
    ) -> None:
        """
        GIVEN:
            - A document that is shared with delete permissions
        WHEN:
            - Its metadata is used for a new document, e.g. when merging
        THEN:
            - The delete permissions are included even while they are not
              enabled, as they are kept for the original document as well
        """
        document = DocumentFactory()
        share(document, user, "delete")

        overrides = DocumentMetadataOverrides.from_document(document)

        assert overrides.view_users == [user.pk]
        assert overrides.change_users == [user.pk]
        assert overrides.delete_users == [user.pk]
        assert overrides.delete_groups == []

    def test_update_merges_delete_grants(self) -> None:
        overrides = DocumentMetadataOverrides(delete_users=[1, 2])
        overrides.update(
            DocumentMetadataOverrides(delete_users=[2, 3], delete_groups=[4]),
        )
        overrides.update(DocumentMetadataOverrides(delete_groups=[5]))

        assert sorted(overrides.delete_users or []) == [1, 2, 3]
        assert sorted(overrides.delete_groups or []) == [4, 5]


def test_grantees_only_include_enabled_actions(user: User, *, enabled: bool) -> None:
    tag = TagFactory()
    share(tag, user, "delete")

    grantees = get_permission_grantees(Tag, [tag.pk])[tag.pk]

    assert set(grantees) == (
        {"view", "change", "delete"} if enabled else {"view", "change"}
    )


@pytest.mark.usefixtures("_enabled")
@pytest.mark.parametrize(
    ("factory", "endpoint"),
    [
        pytest.param(TagFactory, "tags", id="batched"),
        pytest.param(MailAccountFactory, "mail_accounts", id="per-object"),
    ],
)
def test_configuration_is_not_read_per_object(
    rest_api_client: APIClient,
    owner: User,
    user: User,
    factory: type[DjangoModelFactory[Any]],
    endpoint: str,
) -> None:
    """
    GIVEN:
        - Objects of another user, with and without batched permissions
    WHEN:
        - They are listed
    THEN:
        - Whether delete permissions are enabled is not looked up for each one
    """
    for obj in factory.create_batch(10, owner=owner):
        share(obj, user, "delete")
    rest_api_client.force_authenticate(user=user)

    with CaptureQueriesContext(connection) as ctx:
        response = rest_api_client.get(f"/api/{endpoint}/")

    assert [r["user_can_delete"] for r in response.data["results"]] == [True] * 10
    table = ApplicationConfiguration._meta.db_table
    assert len([q for q in ctx.captured_queries if table in q["sql"]]) == 1


@pytest.mark.parametrize(
    ("configured", "environment", "expected"),
    [
        (None, False, False),
        (None, True, True),
        (False, True, False),
        (True, False, True),
    ],
)
def test_application_configuration_takes_precedence(
    settings: Settings,
    *,
    configured: bool | None,
    environment: bool,
    expected: bool,
) -> None:
    settings.DELETE_PERMISSIONS_ENABLED = environment
    ApplicationConfiguration.objects.update_or_create(
        defaults={"delete_permissions_enabled": configured},
    )

    assert delete_permissions_enabled() is expected


def test_environment_applies_without_application_configuration(
    *,
    enabled: bool,
) -> None:
    ApplicationConfiguration.objects.all().delete()

    assert delete_permissions_enabled() is enabled
    assert not ApplicationConfiguration.objects.exists()
