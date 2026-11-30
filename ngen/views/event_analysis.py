from rest_framework import viewsets

from ngen import models, serializers
from ngen.permissions import CustomModelPermissions


class EventAnalysisViewSet(viewsets.ModelViewSet):
    queryset = models.EventAnalysis.objects.all()
    serializer_class = serializers.EventAnalysisSerializer
    permission_classes = [CustomModelPermissions]
