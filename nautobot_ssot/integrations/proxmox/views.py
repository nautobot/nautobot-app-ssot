"""Views implementation for SSOT Proxmox VE."""

from nautobot.apps.ui import (
    Breadcrumbs,
    ModelBreadcrumbItem,
    ObjectDetailContent,
    ObjectFieldsPanel,
    ObjectTextPanel,
    SectionChoices,
    ViewNameBreadcrumbItem,
)
from nautobot.apps.views import (
    ObjectChangeLogViewMixin,
    ObjectDestroyViewMixin,
    ObjectDetailViewMixin,
    ObjectEditViewMixin,
    ObjectListViewMixin,
    ObjectNotesViewMixin,
)

from nautobot_ssot.integrations.proxmox.api.serializers import SSOTProxmoxConfigSerializer
from nautobot_ssot.integrations.proxmox.filters import SSOTProxmoxConfigFilterSet
from nautobot_ssot.integrations.proxmox.forms import SSOTProxmoxConfigFilterForm, SSOTProxmoxConfigForm
from nautobot_ssot.integrations.proxmox.models import SSOTProxmoxConfig
from nautobot_ssot.integrations.proxmox.tables import SSOTProxmoxConfigTable

_BREADCRUMB_ITEMS = [
    ViewNameBreadcrumbItem(view_name="plugins:nautobot_ssot:dashboard", label="Single Source of Truth"),
    ViewNameBreadcrumbItem(view_name="plugins:nautobot_ssot:config", label="SSOT Configs"),
    ModelBreadcrumbItem(model=SSOTProxmoxConfig),
]


class SSOTProxmoxConfigUIViewSet(
    ObjectDestroyViewMixin,
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    ObjectEditViewMixin,
    ObjectChangeLogViewMixin,
    ObjectNotesViewMixin,
):  # pylint: disable=abstract-method
    """SSOTProxmoxConfig UI ViewSet."""

    queryset = SSOTProxmoxConfig.objects.all()
    table_class = SSOTProxmoxConfigTable
    filterset_class = SSOTProxmoxConfigFilterSet
    filterset_form_class = SSOTProxmoxConfigFilterForm
    form_class = SSOTProxmoxConfigForm
    serializer_class = SSOTProxmoxConfigSerializer
    lookup_field = "pk"
    action_buttons = ("add",)

    breadcrumbs = Breadcrumbs(items={"list": _BREADCRUMB_ITEMS, "detail": _BREADCRUMB_ITEMS})
    # pylint: disable=duplicate-code
    object_detail_content = ObjectDetailContent(
        panels=[
            ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields=[
                    "name",
                    "description",
                    "proxmox_instance",
                    "enable_sync_to_nautobot",
                    "job_enabled",
                    "default_ignore_link_local",
                    "use_clusters",
                    "sync_lxc",
                    "sync_nodes_as_devices",
                    "sync_proxmox_tags",
                    "primary_ip_sort_by",
                    "default_clustergroup_name",
                    "default_cluster_name",
                    "default_cluster_type",
                    "default_location",
                    "default_tenant",
                    "default_device_type",
                    "default_device_role",
                    "default_ssot_tag",
                    "node_namespace",
                    "vm_namespace",
                ],
            ),
            ObjectTextPanel(
                weight=200,
                section=SectionChoices.RIGHT_HALF,
                label="Proxmox VE Virtual Machine Status Mappings",
                object_field="default_vm_status_map",
                render_as=ObjectTextPanel.RenderOptions.JSON,
            ),
            ObjectTextPanel(
                weight=300,
                section=SectionChoices.RIGHT_HALF,
                label="Proxmox VE IP Status Mappings",
                object_field="default_ip_status_map",
                render_as=ObjectTextPanel.RenderOptions.JSON,
            ),
            ObjectTextPanel(
                weight=400,
                section=SectionChoices.RIGHT_HALF,
                label="Proxmox VE Node Interface Type Mappings",
                object_field="default_node_interface_type_map",
                render_as=ObjectTextPanel.RenderOptions.JSON,
            ),
        ]
    )
    # pylint: enable=duplicate-code

    def get_form_class(self, **kwargs):
        """Return the form class, bound to the requesting user for create and update.

        The edit form checks the user's permission before it changes the selected External Integration.

        Args:
            **kwargs: Keyword arguments for the parent method.

        Returns:
            type: The form class.
        """
        form_class = super().get_form_class(**kwargs)
        if form_class is SSOTProxmoxConfigForm:
            return type(form_class.__name__, (form_class,), {"user": self.request.user})
        return form_class
