from django.urls import path
from .views import audio_proxy

urlpatterns = [
    path('api/audio-proxy/', audio_proxy, name='audio-proxy'),
]
