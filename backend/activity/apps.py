from django.apps import AppConfig
from django.db.models.signals import post_migrate


class ActivityConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "activity"
    verbose_name = "Agent activity"

    def ready(self) -> None:
        from activity import view

        # Rebuild the view after every migrate: a table that lands later (Source Scout) joins it on its own.
        post_migrate.connect(view.rebuild_after_migrate, sender=self, dispatch_uid="activity_view_rebuild")
