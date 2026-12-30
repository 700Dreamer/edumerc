from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from .finder import find


class SearchThrottle(SimpleRateThrottle):
    """Enough for someone typing quickly, for each account or address."""
    scope = 'search'
    rate = '120/min'

    def get_cache_key(self, request, view):
        ident = request.user.pk if request.user.is_authenticated else self.get_ident(request)
        return self.cache_format % {'scope': self.scope, 'ident': ident}


class SearchView(APIView):
    """GET /api/v1/search/?q=help with fractions: everything customers may see, best first."""
    permission_classes = [permissions.AllowAny]
    throttle_classes = [SearchThrottle]

    def get(self, request):
        text = request.query_params.get('q', '').replace('\x00', '').strip()[:120]
        return Response({'query': text, 'results': find(text) if text else []})
