import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from django.core.exceptions import ImproperlyConfigured
BASE_DIR = Path(__file__).resolve().parent.parent

_env_file = BASE_DIR / '.env'
if _env_file.is_file():
    for _raw in _env_file.read_text(encoding='utf-8').splitlines():
        _line = _raw.strip()
        if not _line or _line.startswith('#') or '=' not in _line:
            continue
        _k, _v = _line.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
DEBUG = os.getenv('DEBUG', '1') == '1'
PRIVATE_TUNNEL_MODE = os.getenv('PRIVATE_TUNNEL_MODE', '0') == '1'
if PRIVATE_TUNNEL_MODE and (os.getenv('ALLOWED_HOSTS', '') not in ('localhost,127.0.0.1', '127.0.0.1,localhost')):
    raise ImproperlyConfigured('PRIVATE_TUNNEL_MODE requires loopback-only ALLOWED_HOSTS.')
SECRET_KEY = os.getenv('SECRET_KEY', 'local-development-only-change-before-deployment')
if not DEBUG and SECRET_KEY == 'local-development-only-change-before-deployment':
    raise ImproperlyConfigured('Set a unique SECRET_KEY when DEBUG=0.')
ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS', 'localhost,127.0.0.1,testserver').split(',')
INSTALLED_APPS = ['django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions', 'django.contrib.messages', 'django.contrib.staticfiles', 'core']
MIDDLEWARE = ['django.middleware.security.SecurityMiddleware', 'whitenoise.middleware.WhiteNoiseMiddleware', 'django.contrib.sessions.middleware.SessionMiddleware', 'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware', 'django.contrib.auth.middleware.AuthenticationMiddleware', 'django.contrib.messages.middleware.MessageMiddleware', 'django.middleware.clickjacking.XFrameOptionsMiddleware']
ROOT_URLCONF = 'config.urls'
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [BASE_DIR / 'templates'], 'APP_DIRS': True, 'OPTIONS': {'context_processors': ['django.template.context_processors.request', 'django.contrib.auth.context_processors.auth', 'django.contrib.messages.context_processors.messages', 'core.context.navigation']}}]
WSGI_APPLICATION = 'config.wsgi.application'
_conn_max_age = int(os.getenv('DB_CONN_MAX_AGE', '60'))
if os.getenv('DATABASE_URL'):
    _parsed = urlparse(os.environ['DATABASE_URL'])
    _qs = parse_qs(_parsed.query)
    _db_options = {}
    _sslmode = _qs.get('sslmode', [os.getenv('POSTGRES_SSLMODE', '')])[0]
    if _sslmode:
        _db_options['sslmode'] = _sslmode
    if os.getenv('POSTGRES_SSLROOTCERT'):
        _db_options['sslrootcert'] = os.environ['POSTGRES_SSLROOTCERT']
    DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': unquote(_parsed.path.lstrip('/')) or os.getenv('POSTGRES_DB', 'centredesk'),
        'USER': unquote(_parsed.username or ''),
        'PASSWORD': unquote(_parsed.password or ''),
        'HOST': _parsed.hostname or '',
        'PORT': str(_parsed.port or os.getenv('POSTGRES_PORT', '5432')),
        'CONN_MAX_AGE': _conn_max_age,
        'CONN_HEALTH_CHECKS': True,
        **({'OPTIONS': _db_options} if _db_options else {}),
    }}
elif os.getenv('POSTGRES_HOST'):
    _db_options = {}
    if os.getenv('POSTGRES_SSLMODE'):
        _db_options['sslmode'] = os.environ['POSTGRES_SSLMODE']
    if os.getenv('POSTGRES_SSLROOTCERT'):
        _db_options['sslrootcert'] = os.environ['POSTGRES_SSLROOTCERT']
    DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('POSTGRES_DB', 'centredesk'),
        'USER': os.getenv('POSTGRES_USER', 'centredesk'),
        'PASSWORD': os.environ['POSTGRES_PASSWORD'],
        'HOST': os.environ['POSTGRES_HOST'],
        'PORT': os.getenv('POSTGRES_PORT', '5432'),
        'CONN_MAX_AGE': _conn_max_age,
        'CONN_HEALTH_CHECKS': True,
        **({'OPTIONS': _db_options} if _db_options else {}),
    }}
else:
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': Path(os.getenv('SQLITE_PATH', BASE_DIR / 'db.sqlite3')), 'OPTIONS': {'timeout': 20, 'transaction_mode': 'IMMEDIATE'}}}
if os.getenv('USE_DB_CACHE', '0' if DEBUG else '1') == '1':
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.db.DatabaseCache', 'LOCATION': 'centredesk_cache'}}
AUTH_PASSWORD_VALIDATORS = [{'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'}, {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'}, {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'}, {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'}]
LANGUAGE_CODE = 'en-in'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']
STORAGES = {'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'}, 'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'}}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
LOGIN_URL = '/accounts/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/accounts/login/'
EMAIL_BACKEND = os.getenv('EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend')
EMAIL_HOST = os.getenv('EMAIL_HOST', '')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = True
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'hello@localhost')
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SECURE = not DEBUG and not PRIVATE_TUNNEL_MODE
SESSION_COOKIE_SECURE = not DEBUG and not PRIVATE_TUNNEL_MODE
SECURE_SSL_REDIRECT = not DEBUG and not PRIVATE_TUNNEL_MODE
SECURE_HSTS_SECONDS = 31536000 if not DEBUG and not PRIVATE_TUNNEL_MODE else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG and not PRIVATE_TUNNEL_MODE
SECURE_HSTS_PRELOAD = not DEBUG and not PRIVATE_TUNNEL_MODE
X_FRAME_OPTIONS = 'DENY'
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
CSRF_TRUSTED_ORIGINS = [x for x in os.getenv('CSRF_TRUSTED_ORIGINS', '').split(',') if x]
# Enable only behind a proxy which strips untrusted X-Forwarded-Proto headers.
if os.getenv('TRUST_PROXY') == '1':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SANDBOX_ENABLED = DEBUG and os.getenv('SANDBOX_ENABLED', '1') == '1'
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'prod': {'format': '%(asctime)s %(levelname)s %(name)s: %(message)s'},
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'prod'},
    },
    'loggers': {
        'django': {'handlers': ['console'], 'level': os.getenv('DJANGO_LOG_LEVEL', 'WARNING' if DEBUG else 'INFO')},
        'django.security': {'handlers': ['console'], 'level': 'WARNING', 'propagate': False},
        'core': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
    },
}
