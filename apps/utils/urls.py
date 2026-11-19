from django.urls import path
from . import views

app_name = "utils"

urlpatterns = [
    path("knowledge-base/document/<int:doc_id>/view/", views.document_view, name="document_view"),
]
