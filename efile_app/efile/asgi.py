import os

from django.core.asgi import get_asgi_application

from efile.request_limits import RequestBodyLimit

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "efile.settings")
application = RequestBodyLimit(get_asgi_application())
