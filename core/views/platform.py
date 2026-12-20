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
from ..models import Institute, Membership, Subscription, Person, Batch, Enrollment, ClassSession, Attendance, AttendanceDisplayPreference, Invoice, Payment, AuditEvent, WhatsAppConnection, BillingSchedule, BillingWaiver, PaymentGatewayConnection, OnlinePaymentAttempt, PlatformPage, OfficialSiteConfig, PlatformAlert, Enquiry, AcademicYear, SubscriptionOrder, PlatformPlanConfig, PlatformGatewayConfig
from ..platform_billing import PLATFORM_PROVIDER_SPECS, save_platform_gateway_config, get_platform_payment_setups, create_platform_checkout_link, verify_platform_razorpay_signature, verify_platform_cashfree_signature, verify_platform_phonepe_signature, activate_paid_subscription_order
from ..storage import delete_local_photo_key
from ..spreadsheet import build_xlsx_bytes
from ..forms import InstituteForm, SignupForm, PersonForm, TeacherForm, BatchForm, BatchQuickPersonForm, EnrollmentForm, SessionForm, InvoiceForm, PaymentForm, BillingScheduleForm, BillingWaiverForm, GatewaySetupForm, OnlineAmountForm, MemberForm, PlanForm, AttendanceFilter, AttendanceHistoryFilter, AttendanceDisplayForm, PublicFeeSearchForm, PublicFeeVerifyForm, WhatsAppConnectionForm, WhatsAppConsentForm, AnnouncementDraftForm, WhatsAppCampaignForm, InstituteSettingsForm, EnquiryForm, EnquiryUpdateForm, StudentImportForm, WeeklyScheduleForm, AcademicYearForm, SessionRolloverForm, SubscriptionCheckoutForm, PlatformProvisionForm, PlatformSubscriptionForm, PlatformPasswordResetForm, PlatformPageForm, OfficialSiteConfigForm, PlatformAlertForm, PlatformPlanConfigForm
from ..access import tenant_view
from ..services import add_months, setup_admission_billing, save_record, sync_person_batches, sync_batch_students, apply_batch_fee_to_student, delete_empty_batch, record_payment, confirm_payment, reject_payment, refund_payment, collect_split_payment, collect_selected_invoices, collect_student_payment, waive_invoice, record_prebilling_waiver, generate_due_invoices, generate_all_due_invoices, generate_weekly_sessions, import_students_csv, convert_enquiry_to_student, rollover_academic_year, submit_subscription_order, approve_subscription_order, create_online_attempt, settle_online_attempt, close_inactive_online_attempt, cancel_online_attempt, provision_institute_for_owner, lock_writable, audit
from ..online_gateway import PROVIDER_SPECS, build_upi_uri, connection_usable_in_runtime, decrypt_config, encrypt_config, encrypt_secret, get_active_connection, is_connection_ready, verify_cashfree_webhook, verify_phonepe_webhook, verify_webhook, gateway_ready
from ..gateways import SandboxGateway
from ..whatsapp import click_to_chat, build_whatsapp_queue, send_official_whatsapp_message, PACING_PRESETS
from ..storage import read_person_photo


from .common import *

__all__ = ['platform', 'platform_access', 'platform_alerts', 'platform_gateway', 'platform_institute_detail', 'platform_orders', 'platform_page_edit', 'platform_pages', 'platform_pricing', 'platform_provision', 'platform_site_edit', 'platform_webhook']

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
                    custom_monthly_price_inr=cd.get('custom_monthly_price_inr'),
                    custom_annual_price_inr=cd.get('custom_annual_price_inr'),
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
                custom_monthly_price_inr=cd.get('custom_monthly_price_inr'),
                custom_annual_price_inr=cd.get('custom_annual_price_inr'),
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
        elif action == 'pause_sub':
            reason = (request.POST.get('pause_reason') or '').strip()[:240]
            sub.status = 'paused'
            sub.paused_at = timezone.now()
            sub.pause_reason = reason
            sub.save(update_fields=['status', 'paused_at', 'pause_reason'])
            audit(inst, request.user, f'subscription paused by operator{": " + reason if reason else ""}', sub)
            messages.warning(request, f'Paused {inst.name} (read-only mode).')
            return redirect('platform_institute_detail', pk=inst.pk)
        elif action == 'resume_sub':
            sub.status = 'active'
            sub.paused_at = None
            sub.pause_reason = ''
            sub.sandbox = False
            if sub.valid_until < timezone.localdate():
                sub.valid_until = timezone.localdate() + timedelta(days=30)
            sub.save()
            audit(inst, request.user, 'subscription resumed by operator', sub)
            messages.success(request, f'Resumed {inst.name} through {sub.valid_until}.')
            return redirect('platform_institute_detail', pk=inst.pk)
        elif action == 'cancel_sub':
            sub.status = 'cancelled'
            sub.paused_at = None
            sub.save(update_fields=['status', 'paused_at'])
            audit(inst, request.user, 'subscription cancelled by operator', sub)
            messages.warning(request, f'Cancelled subscription for {inst.name} (read-only).')
            return redirect('platform_institute_detail', pk=inst.pk)
        elif action == 'extend_year':
            sub.status = 'active'
            sub.paused_at = None
            sub.pause_reason = ''
            sub.sandbox = False
            sub.valid_until = max(sub.valid_until, timezone.localdate()) + timedelta(days=365)
            sub.save()
            audit(inst, request.user, 'subscription extended +365 days by operator', sub)
            messages.success(request, f'Extended {inst.name} by 1 year through {sub.valid_until}.')
            return redirect('platform_institute_detail', pk=inst.pk)
        elif action == 'delete_institute':
            confirm_slug = (request.POST.get('confirm_slug') or '').strip()
            confirm_ack = request.POST.get('confirm_ack') == '1'
            if confirm_slug != inst.slug or not confirm_ack:
                messages.error(request, f'Type exact slug "{inst.slug}" and check the confirmation box to permanently delete this centre.')
                return redirect('platform_institute_detail', pk=inst.pk)
            inst_name = inst.name
            photo_keys = list(Person.objects.filter(institute=inst).exclude(photo_object_key='').values_list('photo_object_key', flat=True))
            student_count = Person.objects.filter(institute=inst, kind='student').count()
            invoice_count = Invoice.objects.filter(institute=inst).count()
            inst.delete()
            for key in photo_keys:
                try:
                    delete_local_photo_key(key)
                except Exception:
                    pass
            messages.success(request, f'Permanently deleted {inst_name} ({student_count} students, {invoice_count} invoices).')
            return redirect('platform')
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
        elif action == 'create_payment_request':
            cycle = request.POST.get('billing_cycle', 'monthly' if (sub.custom_monthly_price_inr and not sub.custom_annual_price_inr) else 'annual')
            if cycle not in ('monthly', 'annual'):
                cycle = 'annual'
            amount_inr = sub.effective_annual_price() if cycle == 'annual' else sub.effective_monthly_price()
            setups = get_platform_payment_setups()
            api_gw = setups['api_gateway']
            upi_setup = setups['upi']
            link_setup = setups['custom_link']
            provider_code = api_gw.provider if (api_gw and api_gw.provider != 'payu') else ('upi_direct' if upi_setup else ('custom_link' if link_setup else 'manual'))
            order = SubscriptionOrder.objects.create(
                institute=inst,
                plan=sub.plan,
                billing_cycle=cycle,
                amount_inr=amount_inr,
                provider=provider_code,
                test_mode=bool(api_gw.test_mode) if (api_gw and provider_code == api_gw.provider) else False,
                status='pending',
                created_by=request.user,
            )
            if api_gw and api_gw.provider != 'payu':
                try:
                    return_url = request.build_absolute_uri(reverse('subscription', kwargs={'slug': inst.slug}))
                    link_id, payment_url = create_platform_checkout_link(api_gw, order, return_url=return_url)
                    order.provider_order_id = link_id
                    order.payment_url = payment_url
                    order.save(update_fields=['provider_order_id', 'payment_url'])
                    messages.success(request, f'Created {order.number} (₹{amount_inr}) with live {api_gw.get_provider_display()} payment link and published it to {inst.name}’s Subscription page.')
                except ValidationError as error:
                    messages.warning(request, f'Created {order.number} (₹{amount_inr}) on {inst.name}’s Subscription page, but live link generation returned: {"; ".join(error.messages)}')
            else:
                if setups['has_any']:
                    messages.success(request, f'Created payment request {order.number} (₹{amount_inr}) on {inst.name}’s Subscription page using your active payment setup.')
                else:
                    messages.info(request, f'Created payment request {order.number} (₹{amount_inr}) on {inst.name}’s Subscription page. Configure Razorpay, Cashfree, PhonePe, Direct UPI, or a Custom Link under Platform Payment Gateways so they can pay directly.')
            audit(inst, request.user, f'created subscription payment request {order.number} (₹{amount_inr})', order)
            return redirect('platform_institute_detail', pk=inst.pk)
        elif action == 'mark_order_paid':
            order = get_object_or_404(SubscriptionOrder, pk=request.POST.get('order_id'), institute=inst)
            try:
                activate_paid_subscription_order(order.pk, provider_payment_id=request.POST.get('payment_ref') or 'superadmin_verified', actor=request.user)
                messages.success(request, f'Verified {order.number} (₹{order.amount_inr}) and activated {inst.name}.')
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
            return redirect('platform_institute_detail', pk=inst.pk)
        elif action == 'cancel_order':
            order = get_object_or_404(SubscriptionOrder, pk=request.POST.get('order_id'), institute=inst)
            if order.status in ('pending', 'pending_verification', 'failed'):
                order.status = 'cancelled'
                order.save(update_fields=['status'])
                messages.info(request, f'Cancelled {order.number}.')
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
    sub_orders = list(SubscriptionOrder.objects.filter(institute=inst)[:15])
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
        'sub_orders': sub_orders,
        'platform_setups': get_platform_payment_setups(),
        'client_subscription_url': request.build_absolute_uri(reverse('subscription', kwargs={'slug': inst.slug})),
    })


@login_required(login_url='/platform/login/')
def platform_gateway(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    if request.method == 'POST':
        provider = (request.POST.get('provider') or '').strip()
        action = request.POST.get('action', 'save')
        if action == 'disable':
            cfg = PlatformGatewayConfig.objects.filter(provider=provider).first()
            if cfg:
                cfg.enabled = False
                cfg.save(update_fields=['enabled', 'updated_at'])
                messages.info(request, f'{cfg.get_provider_display()} disabled for platform subscriptions.')
            return redirect('platform_gateway')
        try:
            obj = save_platform_gateway_config(
                provider,
                enabled=request.POST.get('enabled') == '1',
                test_mode=request.POST.get('test_mode') == '1',
                posted_data=request.POST,
            )
            state_lbl = 'active' if obj.enabled else 'saved (inactive)'
            messages.success(request, f'{obj.get_provider_display()} {state_lbl} in {"Test" if obj.test_mode else "Live"} mode.')
            return redirect('platform_gateway')
        except ValidationError as error:
            messages.error(request, '; '.join(error.messages))

    existing = {c.provider: c for c in PlatformGatewayConfig.objects.all()}
    cards = []
    for code, spec in PLATFORM_PROVIDER_SPECS.items():
        cfg = existing.get(code)
        if not cfg:
            cfg, _ = PlatformGatewayConfig.objects.get_or_create(
                provider=code,
                defaults={'test_mode': spec.get('kind') not in ('manual_qr', 'manual_link'), 'enabled': False},
            )
        decrypted = {}
        if cfg.encrypted_config and os.environ.get('GATEWAY_ENCRYPTION_KEY'):
            try:
                decrypted = decrypt_config(cfg)
            except ValidationError:
                decrypted = {}
        fields = []
        for f in spec['fields']:
            val = ''
            if not f['secret']:
                val = decrypted.get(f['name'], '') or (cfg.key_id if f['name'] in ('key_id', 'app_id', 'merchant_id', 'merchant_key', 'upi_id', 'payment_url') else '')
            fields.append({**f, 'value': val})
        is_manual = spec.get('kind') in ('manual_qr', 'manual_link')
        webhook_url = '' if is_manual else request.build_absolute_uri(reverse('platform_webhook', kwargs={'provider': code, 'token': cfg.webhook_token}))
        cards.append({
            'code': code,
            'spec': spec,
            'cfg': cfg,
            'fields': fields,
            'is_manual': is_manual,
            'has_key': bool(cfg.key_id),
            'has_secret': bool(cfg.encrypted_key_secret),
            'has_webhook_secret': bool(cfg.encrypted_webhook_secret),
            'webhook_url': webhook_url,
        })
    encryption_ready = bool(os.environ.get('GATEWAY_ENCRYPTION_KEY'))
    recent_orders = list(SubscriptionOrder.objects.select_related('institute')[:12])
    return render(request, 'core/platform_gateway.html', {
        'title': 'Platform payment gateways',
        'cards': cards,
        'encryption_ready': encryption_ready,
        'recent_orders': recent_orders,
    })


@login_required(login_url='/platform/login/')
def platform_orders(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    if request.method == 'POST':
        order = get_object_or_404(SubscriptionOrder, pk=request.POST.get('order_id'))
        action = request.POST.get('action')
        if action == 'mark_paid':
            try:
                activate_paid_subscription_order(order.pk, provider_payment_id=request.POST.get('payment_ref') or 'manual_operator', actor=request.user)
                messages.success(request, f'Marked {order.number} paid and extended {order.institute.name}.')
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
        elif action == 'cancel_order' and order.status in ('pending', 'pending_verification', 'failed'):
            order.status = 'cancelled'
            order.save(update_fields=['status'])
            messages.info(request, f'Cancelled {order.number}.')
        elif action == 'mark_refunded' and order.status == 'paid':
            order.status = 'refunded'
            order.save(update_fields=['status'])
            audit(order.institute, request.user, f'subscription order refunded · {order.number}', order)
            messages.warning(request, f'Marked {order.number} as refunded. Review {order.institute.name} validity dates if needed.')
        return redirect('platform_orders')

    status_filter = request.GET.get('status', 'all')
    qs = SubscriptionOrder.objects.select_related('institute', 'created_by')
    if status_filter != 'all' and status_filter in dict(SubscriptionOrder.STATUSES):
        qs = qs.filter(status=status_filter)
    orders = list(qs[:100])
    total_paid = sum((o.amount_inr for o in orders if o.status == 'paid'), 0)
    return render(request, 'core/platform_orders.html', {
        'title': 'Platform subscription orders',
        'orders': orders,
        'status_filter': status_filter,
        'statuses': SubscriptionOrder.STATUSES,
        'total_paid': total_paid,
    })


@csrf_exempt
@require_POST
def platform_webhook(request, provider, token):
    cfg = get_object_or_404(PlatformGatewayConfig, provider=provider, webhook_token=token)
    if not cfg.enabled:
        return HttpResponse('Gateway disabled', status=403)
    raw_body = request.body
    try:
        if provider == 'razorpay':
            payload = verify_platform_razorpay_signature(cfg, raw_body, request.headers.get('X-Razorpay-Signature', ''))
            event_id = request.headers.get('X-Razorpay-Event-Id', '') or None
            event_type = payload.get('event', '')
            if event_type != 'payment_link.paid':
                return HttpResponse('Ignored', status=200)
            link_entity = ((payload.get('payload') or {}).get('payment_link') or {}).get('entity') or {}
            pay_entity = ((payload.get('payload') or {}).get('payment') or {}).get('entity') or {}
            ref_hex = link_entity.get('reference_id', '')
            paise = link_entity.get('amount_paid') or pay_entity.get('amount')
            payment_id = str(pay_entity.get('id') or '')
            if link_entity.get('currency') != 'INR' or pay_entity.get('status') != 'captured' or not ref_hex:
                return HttpResponse('Unverified payment', status=400)
            order = SubscriptionOrder.objects.filter(token=uuid.UUID(ref_hex)).first()
            if not order:
                return HttpResponse('Order not found', status=404)
            activate_paid_subscription_order(
                order.pk,
                provider_payment_id=payment_id,
                event_id=event_id,
                paid_amount_inr=Decimal(paise) / Decimal('100') if paise is not None else None,
            )
            return HttpResponse('OK', status=200)

        if provider == 'cashfree':
            payload = verify_platform_cashfree_signature(
                cfg,
                raw_body,
                request.headers.get('x-webhook-timestamp', ''),
                request.headers.get('x-webhook-signature', ''),
            )
            data = payload.get('data') or {}
            link_data = data.get('link') or data
            ref_hex = str(link_data.get('link_id') or '')
            if not ref_hex or str(link_data.get('link_status') or '').upper() != 'PAID':
                return HttpResponse('Ignored', status=200)
            order = SubscriptionOrder.objects.filter(token=uuid.UUID(ref_hex)).first()
            if not order:
                return HttpResponse('Order not found', status=404)
            activate_paid_subscription_order(
                order.pk,
                provider_payment_id=str(data.get('cf_payment_id') or link_data.get('cf_link_id') or ''),
                event_id=request.headers.get('x-webhook-id') or None,
                paid_amount_inr=link_data.get('link_amount_paid') or link_data.get('link_amount'),
            )
            return HttpResponse('OK', status=200)

        if provider == 'phonepe':
            import json as _json
            body_json = _json.loads(raw_body)
            payload = verify_platform_phonepe_signature(cfg, body_json.get('response', ''), request.headers.get('X-VERIFY', ''))
            data = payload.get('data') or {}
            if payload.get('code') != 'PAYMENT_SUCCESS':
                return HttpResponse('Ignored', status=200)
            ref_hex = str(data.get('merchantTransactionId') or '')
            paise = data.get('amount')
            order = SubscriptionOrder.objects.filter(token=uuid.UUID(ref_hex)).first()
            if not order:
                return HttpResponse('Order not found', status=404)
            activate_paid_subscription_order(
                order.pk,
                provider_payment_id=str(data.get('transactionId') or ''),
                event_id=f"phonepe:{data.get('transactionId')}" if data.get('transactionId') else None,
                paid_amount_inr=Decimal(paise) / Decimal('100') if paise is not None else None,
            )
            return HttpResponse('OK', status=200)

        return HttpResponse('Unsupported provider', status=400)
    except (ValidationError, ValueError) as exc:
        return HttpResponse(str(exc), status=400)

