"""Operator CLI to provision a new institute or branch with a preferred owner password."""
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from core.services import provision_institute_for_owner


class Command(BaseCommand):
    help = 'Provision a new institute (or branch) and owner account without requiring SMTP.'

    def add_arguments(self, parser):
        parser.add_argument('--institute', required=True, help='Institute or branch display name')
        parser.add_argument('--username', required=True, help='Owner username')
        parser.add_argument('--email', default='', help='Owner email address')
        parser.add_argument('--password', default='', help='Preferred initial password (min 8 chars, required for new user)')
        parser.add_argument('--prefix', default='CD', help='1-8 letter person code prefix (default: CD)')
        parser.add_argument('--plan', default='starter', choices=['starter', 'growth', 'scale'])
        parser.add_argument('--days', type=int, default=30, help='Subscription validity in days (default: 30)')
        parser.add_argument('--add-branch', action='store_true', help='Attach institute to an existing owner username')

    def handle(self, *args, **options):
        try:
            tenant, user = provision_institute_for_owner(
                institute_name=options['institute'],
                owner_username=options['username'],
                owner_email=options['email'],
                password=options['password'],
                code_prefix=options['prefix'],
                plan=options['plan'],
                days=options['days'],
                add_branch=options['add_branch'],
            )
        except ValidationError as error:
            raise CommandError('; '.join(error.messages))
        self.stdout.write(
            f'Provisioned {tenant.name} (slug={tenant.slug}) for owner {user.username}. '
            f'Dashboard: /i/{tenant.slug}/ · Public portal: /pay/{tenant.slug}/'
        )
