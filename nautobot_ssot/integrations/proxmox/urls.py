"""URL patterns for nautobot_ssot Proxmox VE integration."""

from nautobot.apps.urls import NautobotUIViewSetRouter

from nautobot_ssot.integrations.proxmox import views

router = NautobotUIViewSetRouter()
router.register("config/proxmox", viewset=views.SSOTProxmoxConfigUIViewSet)

urlpatterns = router.urls
