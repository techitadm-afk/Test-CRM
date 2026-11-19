import mimetypes
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404

from .models import KnowledgeBaseDocument


@login_required
def document_view(request, doc_id):
    doc = get_object_or_404(KnowledgeBaseDocument, pk=doc_id)
    if not doc.file or not doc.file.storage.exists(doc.file.name):
        raise Http404("File not found")

    content_type, _ = mimetypes.guess_type(doc.file.name)
    file_handle = doc.file.open("rb")
    response = FileResponse(file_handle, content_type=content_type or "application/octet-stream")
    filename = doc.file.name.split("/")[-1]
    response["Content-Disposition"] = f'inline; filename="{filename}"'
    return response
