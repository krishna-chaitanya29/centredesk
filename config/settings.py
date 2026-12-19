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
MIDDLEWARE = ['django.middleware.security.SecurityMiddleware', 'whitenoise.middleware.WhiteNoiseMiddleware', 'django.contrib.sessions.middleware.SessionMiddleware', 'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware', 'django.contrib.auth.middleware.AuthenticationMiddleware', 'django.contrib.messages.middleware.MessageMiddleware', 'django.middleware.clickjacking.XFrameOptionsMiddleware', 'core.middleware.SecurityHeadersMiddleware']
ROOT_URLCONF = 'config.urls'
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [BASE_DIR / 'templates'], 'APP_DIRS': True, 'OPTIONS': {'context_processors': ['django.template.context_processors.request', 'django.contrib.auth.context_processors.auth', 'django.contrib.messages.context_processors.messages', 'core.context.navigation']}}]
WSGI_APPLICATION = 'config.wsgi.application'
_conn_max_age = int(os.getenv('DB_CONN_MAX_AGE', '60'))

def build_database_config(env=None):
    env = os.environ if env is None else env
    conn_max_age = int(env.get('DB_CONN_MAX_AGE', '60'))
    db_url = env.get('DATABASE_URL', '')
    if db_url:
        parsed = urlparse(db_url)
        qs = parse_qs(parsed.query)
        scheme = (parsed.scheme or '').lower()
        if scheme.startswith('mysql'):
            db_options = {
                'charset': 'utf8mb4',
                'init_command': "SET sql_mode='STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION'",
            }
            ssl_flag = qs.get('ssl', [qs.get('ssl-mode', [env.get('MYSQL_SSL', '')])[0]])[0].lower()
            ssl_ca = qs.get('ssl_ca', [env.get('MYSQL_SSL_CA', '')])[0]
            if ssl_ca:
                db_options['ssl'] = {'ca': ssl_ca}
            elif scheme == 'mysqls' or ssl_flag in ('1', 'true', 'required', 'preferred'):
                db_options['ssl'] = {'check_hostname': False}
            return {
                'ENGINE': 'django.db.backends.mysql',
                'NAME': unquote(parsed.path.lstrip('/')) or env.get('MYSQL_DB', 'centredesk'),
                'USER': unquote(parsed.username or ''),
                'PASSWORD': unquote(parsed.password or ''),
                'HOST': parsed.hostname or '',
                'PORT': str(parsed.port or env.get('MYSQL_PORT', '3306')),
                'CONN_MAX_AGE': conn_max_age,
                'CONN_HEALTH_CHECKS': True,
                'OPTIONS': db_options,
            }
        db_options = {}
        sslmode = qs.get('sslmode', [env.get('POSTGRES_SSLMODE', '')])[0]
        if sslmode:
            db_options['sslmode'] = sslmode
        if env.get('POSTGRES_SSLROOTCERT'):
            db_options['sslrootcert'] = env['POSTGRES_SSLROOTCERT']
        return {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': unquote(parsed.path.lstrip('/')) or env.get('POSTGRES_DB', 'centredesk'),
            'USER': unquote(parsed.username or ''),
            'PASSWORD': unquote(parsed.password or ''),
            'HOST': parsed.hostname or '',
            'PORT': str(parsed.port or env.get('POSTGRES_PORT', '5432')),
            'CONN_MAX_AGE': conn_max_age,
            'CONN_HEALTH_CHECKS': True,
            **({'OPTIONS': db_options} if db_options else {}),
        }
    if env.get('MYSQL_HOST'):
        db_options = {
            'charset': 'utf8mb4',
            'init_command': "SET sql_mode='STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION'",
        }
        if env.get('MYSQL_SSL_CA'):
            db_options['ssl'] = {'ca': env['MYSQL_SSL_CA']}
        elif env.get('MYSQL_SSL', '').lower() in ('1', 'true', 'required'):
            db_options['ssl'] = {'check_hostname': False}
        return {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': env.get('MYSQL_DB', 'centredesk'),
            'USER': env.get('MYSQL_USER', 'centredesk'),
            'PASSWORD': env['MYSQL_PASSWORD'],
            'HOST': env['MYSQL_HOST'],
            'PORT': env.get('MYSQL_PORT', '3306'),
            'CONN_MAX_AGE': conn_max_age,
            'CONN_HEALTH_CHECKS': True,
            'OPTIONS': db_options,
        }
    if env.get('POSTGRES_HOST'):
        db_options = {}
        if env.get('POSTGRES_SSLMODE'):
            db_options['sslmode'] = env['POSTGRES_SSLMODE']
        if env.get('POSTGRES_SSLROOTCERT'):
            db_options['sslrootcert'] = env['POSTGRES_SSLROOTCERT']
        return {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': env.get('POSTGRES_DB', 'centredesk'),
            'USER': env.get('POSTGRES_USER', 'centredesk'),
            'PASSWORD': env['POSTGRES_PASSWORD'],
            'HOST': env['POSTGRES_HOST'],
            'PORT': env.get('POSTGRES_PORT', '5432'),
            'CONN_MAX_AGE': conn_max_age,
            'CONN_HEALTH_CHECKS': True,
            **({'OPTIONS': db_options} if db_options else {}),
        }
    return {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': Path(env.get('SQLITE_PATH', BASE_DIR / 'db.sqlite3')),
        'OPTIONS': {'timeout': 20, 'transaction_mode': 'IMMEDIATE'},
    }

DATABASES = {'default': build_database_config()}
if os.getenv('SOURCE_DATABASE_URL'):
    DATABASES['source_pg'] = build_database_config({'DATABASE_URL': os.environ['SOURCE_DATABASE_URL']})
REDIS_URL = os.getenv('REDIS_URL', '').strip()
if REDIS_URL:
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.redis.RedisCache', 'LOCATION': REDIS_URL}}
    SESSION_ENGINE = 'django.contrib.sessions.backends.cached_db'
elif os.getenv('USE_DB_CACHE', '0' if DEBUG else '1') == '1':
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.db.DatabaseCache', 'LOCATION': 'centredesk_cache'}}
AUTH_PASSWORD_VALIDATORS = [{'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'}, {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'}, {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'}, {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'}]
LANGUAGE_CODE = 'en-in'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']
MEDIA_ROOT = Path(os.getenv('MEDIA_ROOT', BASE_DIR / 'media'))
OCI_MEDIA_PAR_URL = os.getenv('OCI_MEDIA_PAR_URL', '').strip()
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
