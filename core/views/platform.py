import csv
import os
import re
import uuid
import calendar
import secrets
from io import BytesIO
from datetime import date as date_cls, timedelta
from urllib.parse import urlencode
from decimal import Decimal
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.core.exceptions import ValidationError, PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction, connection
from django.db.models import Q, BooleanField, Case, Prefetch, Value, When
from django.http import HttpResponse, Http404, FileResponse, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from qrcode import QRCode
from qrcode.image.svg import SvgPathImage
from ..models import Institute, Membership, Subscription, Person, Batch, Enrollment, ClassSession, Attendance, AttendanceDisplayPreference, Invoice, Payment, AuditEvent, WhatsAppConnection, BillingSchedule, BillingWaiver, PaymentGatewayConnection, OnlinePaymentAttempt, PlatformPage, OfficialSiteConfig, PlatformAlert, Enquiry, AcademicYear, SubscriptionOrder, PlatformPlanConfig
from ..spreadsheet import build_xlsx_bytes
from ..forms import InstituteForm, SignupForm, PersonForm, TeacherForm, BatchForm, BatchQuickPersonForm, EnrollmentForm, SessionForm, InvoiceForm, PaymentForm, BillingScheduleForm, BillingWaiverForm, GatewaySetupForm, OnlineAmountForm, MemberForm, PlanForm, AttendanceFilter, AttendanceHistoryFilter, AttendanceDisplayForm, PublicFeeSearchForm, PublicFeeVerifyForm, WhatsAppConnectionForm, WhatsAppConsentForm, AnnouncementDraftForm, WhatsAppCampaignForm, InstituteSettingsForm, EnquiryForm, EnquiryUpdateForm, StudentImportForm, WeeklyScheduleForm, AcademicYearForm, SessionRolloverForm, SubscriptionCheckoutForm, PlatformProvisionForm, PlatformSubscriptionForm, PlatformPasswordResetForm, PlatformPageForm, OfficialSiteConfigForm, PlatformAlertForm, PlatformPlanConfigForm
from ..access import tenant_view
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..storage import read_person_photo


from .common import *

__all__ = ['platform', 'platform_access', 'platform_alerts', 'platform_institute_detail', 'platform_page_edit', 'platform_pages', 'platform_pricing', 'platform_provision', 'platform_site_edit']

@login_required(login_url='/platform/login/')
def platform_pages(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    edited = {item.key: item for item in PlatformPage.objects.select_related('updated_by')}
    rows = [{'key': key, 'title': title, 'saved': edited.get(key)} for key, (title, _) in POLICY_CONTENT.items()]
    return render(request, 'core/platform_pages.html', {'title': 'Public pages', 'rows': rows})


@login_required(login_url='/platform/login/')
def platform_page_edit(request, page):
    if not request.user.is_superuser:
        raise PermissionDenied
    if page not in POLICY_CONTENT:
        raise Http404
    default_title, default_paragraphs = POLICY_CONTENT[page]
    saved = PlatformPage.objects.filter(key=page).first()
    initial = {
        'title': saved.title if saved else default_title,
        'body': saved.body if saved else '\n\n'.join(default_paragraphs),
        'contact_email': saved.contact_email if saved else os.getenv('SUPPORT_EMAIL', 'kc.koti85131@gmail.com'),
        'contact_phone': saved.contact_phone if saved else os.getenv('SUPPORT_PHONE', '+91 8309291184'),
        'contact_address': saved.contact_address if saved else os.getenv('BUSINESS_ADDRESS', 'Hyderabad, Telangana, India'),
    }
    form = PlatformPageForm(request.POST or None, initial=initial, is_contact=page == 'contact')
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        PlatformPage.objects.update_or_create(key=page, defaults={
            'title': data['title'], 'body': data['body'],
            'contact_email': data.get('contact_email', ''),
            'contact_phone': data.get('contact_phone', ''),
            'contact_address': data.get('contact_address', ''),
            'updated_by': request.user,
        })
        messages.success(request, f'{data["title"]} is now live on the public site.')
        return redirect('platform_page_edit', page=page)
    return render(request, 'core/platform_page_edit.html', {
        'title': f'Edit {default_title}', 'page_key': page, 'page_title': default_title,
        'form': form, 'saved': saved,
    })


@login_required(login_url='/platform/login/')
def platform_site_edit(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    site = OfficialSiteConfig.objects.first() or OfficialSiteConfig()
    form = OfficialSiteConfigForm(request.POST or None, instance=site)
    if request.method == 'POST' and form.is_valid():
        obj = form.save(commit=False)
        obj.updated_by = request.user
        obj.save()
        messages.success(request, 'Official landing page settings saved and published live.')
        return redirect('platform_site_edit')
    return render(request, 'core/platform_site_edit.html', {'title': 'Official landing page', 'form': form, 'site': site})


@login_required(login_url='/platform/login/')
def platform_alerts(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    form = PlatformAlertForm(request.POST if (request.method == 'POST' and request.POST.get('action') == 'create') else None)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create' and form.is_valid():
            obj = form.save(commit=False)
            obj.created_by = request.user
            obj.save()
            form.save_m2m()
            messages.success(request, f'Alert "{obj.title}" published.')
            return redirect('platform_alerts')
        elif action == 'toggle':
            alert = get_object_or_404(PlatformAlert, pk=request.POST.get('alert_id'))
            alert.active = not alert.active
            alert.save(update_fields=['active'])
            messages.success(request, f'Alert "{alert.title}" {"activated" if alert.active else "paused"}.')
            return redirect('platform_alerts')
        elif action == 'delete':
            alert = get_object_or_404(PlatformAlert, pk=request.POST.get('alert_id'))
            alert.delete()
            messages.success(request, 'Alert deleted.')
            return redirect('platform_alerts')
    alerts = list(PlatformAlert.objects.prefetch_related('target_institutes').select_related('created_by'))
    active_alerts_count = sum(1 for a in alerts if a.active)
    paused_alerts_count = len(alerts) - active_alerts_count
    global_alerts_count = sum(1 for a in alerts if a.target_all)
    targeted_alerts_count = len(alerts) - global_alerts_count
    return render(request, 'core/platform_alerts.html', {
        'title': 'Broadcast alerts',
        'form': form,
        'alerts': alerts,
        'active_alerts_count': active_alerts_count,
        'paused_alerts_count': paused_alerts_count,
        'global_alerts_count': global_alerts_count,
        'targeted_alerts_count': targeted_alerts_count,
    })


@login_required(login_url='/platform/login/')
def platform_pricing(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    defaults = Subscription.PLAN_DETAILS
    for code, info in defaults.items():
        PlatformPlanConfig.objects.get_or_create(
            code=code,
            defaults={
                'label': info['label'],
                'monthly_price_inr': info['price_inr'],
                'annual_price_inr': info['price_inr'] * 10,
                'student_limit': info['students'],
                'summary': info['summary'],
                'is_featured': code == 'growth',
                'is_active': True,
            },
        )
    plans_qs = list(PlatformPlanConfig.objects.all().order_by('monthly_price_inr', 'pk'))
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'save_plan':
            code = request.POST.get('code')
            obj = get_object_or_404(PlatformPlanConfig, code=code)
            form = PlatformPlanConfigForm(request.POST, instance=obj, prefix=code)
            if form.is_valid():
                form.save()
                messages.success(request, f'Updated {obj.label} plan pricing and details.')
                return redirect('platform_pricing')
        elif action == 'approve_order':
            try:
                order = approve_subscription_order(request.user, request.POST.get('order_id'))
                messages.success(request, f'Activated {order.number} for {order.institute.name}.')
            except (ValidationError, SubscriptionOrder.DoesNotExist) as error:
                messages.error(request, '; '.join(error.messages) if isinstance(error, ValidationError) else 'Order not found.')
            return redirect('platform_pricing')
        elif action == 'cancel_order':
            order = get_object_or_404(SubscriptionOrder, pk=request.POST.get('order_id'))
            if order.status == 'pending_verification':
                order.status = 'cancelled'
                order.save(update_fields=['status'])
                messages.info(request, f'Cancelled {order.number}.')
            return redirect('platform_pricing')
    plan_forms = [(obj, PlatformPlanConfigForm(instance=obj, prefix=obj.code)) for obj in plans_qs]
    orders = list(SubscriptionOrder.objects.select_related('institute', 'created_by')[:50])
    pending_orders_count = sum(1 for o in orders if o.status == 'pending_verification')
    paid_orders_count = sum(1 for o in orders if o.status == 'paid')
    active_plans_count = sum(1 for p in plans_qs if p.is_active)
    return render(request, 'core/platform_pricing.html', {
        'title': 'Platform plans & pricing',
        'plan_forms': plan_forms,
        'orders': orders,
        'pending_orders_count': pending_orders_count,
        'paid_orders_count': paid_orders_count,
        'active_plans_count': active_plans_count,
    })


@login_required(login_url='/platform/login/')
def platform(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    from django.contrib.auth import get_user_model
    User = get_user_model()
    provision_form = PlatformProvisionForm(request.POST if request.POST.get('action') == 'provision' else None)
    reset_form = PlatformPasswordResetForm(request.POST if request.POST.get('action') == 'reset_password' else None)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'provision' and provision_form.is_valid():
            cd = provision_form.cleaned_data
            try:
                tenant, owner_user = provision_institute_for_owner(
                    institute_name=cd['institute_name'],
                    owner_username=cd['owner_username'],
                    owner_email=cd['owner_email'],
                    password=cd['password'],
                    code_prefix=cd['code_prefix'],
                    plan=cd['plan'],
                    days=cd['days'],
                    add_branch=cd['add_branch'],
                    custom_student_limit=cd.get('custom_student_limit'),
                    offered_note=cd.get('offered_note') or '',
                )
                messages.success(request, f'Provisioned {tenant.name} (/i/{tenant.slug}/) for {owner_user.username}. Share the new password through a secure channel.')
                return redirect('platform_institute_detail', pk=tenant.pk)
            except ValidationError as error:
                provision_form.add_error(None, '; '.join(error.messages))
        elif action == 'reset_password' and reset_form.is_valid():
            target = User.objects.filter(username=reset_form.cleaned_data['username'].strip()).first()
            if not target:
                reset_form.add_error('username', 'No user found with that username.')
            else:
                target.set_password(reset_form.cleaned_data['new_password'])
                target.save(update_fields=['password'])
                messages.success(request, f'Password updated for {target.username}. Share it through a secure channel.')
                return redirect('platform')
        elif action == 'extend_sub':
            inst = get_object_or_404(Institute, pk=request.POST.get('institute_id'))
            sub = inst.subscription
            plan = request.POST.get('plan', sub.plan)
            if plan in dict(Subscription.PLANS):
                sub.plan = plan
            sub.status = 'active'
            sub.sandbox = False
            sub.valid_until = max(sub.valid_until, timezone.localdate()) + timedelta(days=30)
            sub.save()
            audit(inst, request.user, 'subscription extended by operator', sub)
            messages.success(request, f'Extended {inst.name} ({sub.get_plan_display()}) through {sub.valid_until}.')
            return redirect('platform')
    institutes = list(Institute.objects.select_related('subscription').prefetch_related('membership_set__user').order_by('-created_at'))
    rows = []
    for inst in institutes:
        owners = [m.user.username for m in inst.membership_set.all() if m.role == 'owner']
        people = list(Person.objects.filter(institute=inst).only('kind', 'active', 'photo_object_key', 'photo_size_bytes', 'photo_jpeg'))
        active_students = sum(1 for p in people if p.kind == 'student' and p.active)
        photo_bytes = sum(p.photo_size_bytes or (len(p.photo_jpeg) if p.photo_jpeg else 0) for p in people)
        limit = inst.subscription.student_limit or 0
        rows.append({
            'institute': inst,
            'owners': owners,
            'active_students': active_students,
            'total_people': len(people),
            'team_count': inst.membership_set.count(),
            'photo_kb': round(photo_bytes / 1024, 1),
            'usage_pct': min(100, round(active_students * 100 / limit)) if limit > 0 else 0,
        })
    pending_orders_count = SubscriptionOrder.objects.filter(status='pending_verification').count()
    return render(request, 'core/platform.html', {
        'title': 'Platform operator',
        'rows': rows,
        'writable_count': sum(1 for r in rows if r['institute'].subscription.writable),
        'total_students': sum(r['active_students'] for r in rows),
        'total_people_all': sum(r['total_people'] for r in rows),
        'total_photo_mb': round(sum(r['photo_kb'] for r in rows) / 1024, 2),
        'pending_orders_count': pending_orders_count,
        'provision_form': provision_form,
        'reset_form': reset_form,
        'plans': Subscription.PLANS,
    })


@login_required(login_url='/platform/login/')
def platform_provision(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    provision_form = PlatformProvisionForm(request.POST or None)
    if request.method == 'POST' and provision_form.is_valid():
        cd = provision_form.cleaned_data
        try:
            tenant, owner_user = provision_institute_for_owner(
                institute_name=cd['institute_name'],
                owner_username=cd['owner_username'],
                owner_email=cd['owner_email'],
                password=cd['password'],
                code_prefix=cd['code_prefix'],
                plan=cd['plan'],
                days=cd['days'],
                add_branch=cd['add_branch'],
                custom_student_limit=cd.get('custom_student_limit'),
                offered_note=cd.get('offered_note') or '',
            )
            messages.success(request, f'Provisioned {tenant.name} (/i/{tenant.slug}/) for {owner_user.username}. Share the new password through a secure channel.')
            return redirect('platform_institute_detail', pk=tenant.pk)
        except ValidationError as error:
            provision_form.add_error(None, '; '.join(error.messages))
    return render(request, 'core/platform_provision.html', {
        'title': 'Provision institute',
        'form': provision_form,
    })


@login_required(login_url='/platform/login/')
def platform_access(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    from django.contrib.auth import get_user_model
    User = get_user_model()
    reset_form = PlatformPasswordResetForm(request.POST or None)
    if request.method == 'POST' and reset_form.is_valid():
        target = User.objects.filter(username=reset_form.cleaned_data['username'].strip()).first()
        if not target:
            reset_form.add_error('username', 'No user found with that username.')
        else:
            target.set_password(reset_form.cleaned_data['new_password'])
            target.save(update_fields=['password'])
            messages.success(request, f'Password updated for {target.username}. Share it through a secure channel.')
            return redirect('platform')
    return render(request, 'core/platform_access.html', {
        'title': 'Reset user password',
        'form': reset_form,
    })


@login_required(login_url='/platform/login/')
def platform_institute_detail(request, pk):
    if not request.user.is_superuser:
        raise PermissionDenied
    from django.contrib.auth import get_user_model
    User = get_user_model()
    inst = get_object_or_404(Institute.objects.select_related('subscription'), pk=pk)
    sub = inst.subscription
    sub_form = PlatformSubscriptionForm(request.POST if request.POST.get('action') == 'save_subscription' else None, instance=sub)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'save_subscription' and sub_form.is_valid():
            obj = sub_form.save(commit=False)
            obj.sandbox = False
            obj.save()
            audit(inst, request.user, 'subscription updated by operator', obj)
            messages.success(request, f'Subscription updated for {inst.name}.')
            return redirect('platform_institute_detail', pk=inst.pk)
        elif action == 'reset_member_password':
            target = get_object_or_404(User, pk=request.POST.get('user_id'), membership__institute=inst)
            new_pw = (request.POST.get('new_password') or '').strip()
            if len(new_pw) < 8:
                messages.error(request, 'Password must be at least 8 characters.')
            else:
                target.set_password(new_pw)
                target.save(update_fields=['password'])
                messages.success(request, f'Password updated for {target.username}. Share it through a secure channel.')
                return redirect('platform_institute_detail', pk=inst.pk)
    people = list(Person.objects.filter(institute=inst).only('kind', 'active', 'photo_object_key', 'photo_size_bytes', 'photo_jpeg', 'whatsapp_opt_in'))
    photo_bytes = sum(p.photo_size_bytes or (len(p.photo_jpeg) if p.photo_jpeg else 0) for p in people)
    photo_count = sum(1 for p in people if p.has_photo)
    invoices = list(Invoice.objects.filter(institute=inst).prefetch_related('payments'))
    total_billed = sum((i.amount for i in invoices), Decimal('0'))
    total_collected = sum((i.paid for i in invoices), Decimal('0'))
    total_pending = sum((i.balance for i in invoices), Decimal('0'))
    memberships = list(Membership.objects.filter(institute=inst).select_related('user').order_by('role', 'user__username'))
    gateway = PaymentGatewayConnection.objects.filter(institute=inst, provider='razorpay').first()
    whatsapp = WhatsAppConnection.objects.filter(institute=inst).first()
    counts = {
        'active_students': sum(1 for p in people if p.kind == 'student' and p.active),
        'inactive_students': sum(1 for p in people if p.kind == 'student' and not p.active),
        'teachers': sum(1 for p in people if p.kind == 'teacher'),
        'staff': sum(1 for p in people if p.kind == 'staff'),
        'total_people': len(people),
        'batches_active': Batch.objects.filter(institute=inst, active=True).count(),
        'batches_inactive': Batch.objects.filter(institute=inst, active=False).count(),
        'sessions': ClassSession.objects.filter(institute=inst).count(),
        'attendance': Attendance.objects.filter(institute=inst).count(),
        'invoices': len(invoices),
        'payments_confirmed': Payment.objects.filter(institute=inst, status='confirmed').count(),
        'payments_pending': Payment.objects.filter(institute=inst, status='pending_confirmation').count(),
        'online_attempts': OnlinePaymentAttempt.objects.filter(institute=inst).count(),
        'audit_events': AuditEvent.objects.filter(institute=inst).count(),
        'whatsapp_opt_in': sum(1 for p in people if p.whatsapp_opt_in),
    }
    total_rows = sum(counts[k] for k in ('total_people', 'batches_active', 'batches_inactive', 'sessions', 'attendance', 'invoices', 'payments_confirmed', 'payments_pending', 'online_attempts', 'audit_events')) + len(memberships)
    return render(request, 'core/platform_institute.html', {
        'title': f'Platform · {inst.name}',
        'inst': inst,
        'sub': sub,
        'sub_form': sub_form,
        'counts': counts,
        'photo_count': photo_count,
        'photo_kb': round(photo_bytes / 1024, 1),
        'photo_mb': round(photo_bytes / (1024 * 1024), 2),
        'total_rows': total_rows,
        'total_billed': total_billed,
        'total_collected': total_collected,
        'total_pending': total_pending,
        'memberships': memberships,
        'gateway': gateway,
        'whatsapp': whatsapp,
        'recent_audits': AuditEvent.objects.filter(institute=inst).select_related('actor')[:30],
    })

