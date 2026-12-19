from django.apps import AppConfig


class CrmConfig(AppConfig):
    name = "apps.crm"
    label = "crm"
    verbose_name = "CRM"

    def ready(self):
        from apps.crm.services import numbering
        numbering.connect()
        from apps.crm.services import documents
        documents.connect()
        from apps.crm import live
        live.connect()
