from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.staticfiles.views import serve as static_serve
from django.urls import path, re_path
from django.views.generic import RedirectView

from clinic import views, views_finance, views_stock
from clinic.auth import ThrottledLoginView

admin.site.site_header = "JanAna clinic — настройки"
admin.site.site_title = "JanAna CRM"
admin.site.index_title = "Настройки"

urlpatterns = [
    path("", views.schedule, name="schedule"),
    path("setup/", views.first_run, name="first_run"),
    path("login/", ThrottledLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),

    path("appointments/new/", views.appointment_form, name="appointment_new"),
    path("appointments/<int:pk>/", views.appointment_form, name="appointment_edit"),
    path("appointments/<int:pk>/status/", views.appointment_status, name="appointment_status"),
    path("appointments/<int:pk>/move/", views.appointment_move, name="appointment_move"),
    path("appointments/<int:pk>/whatsapp/", views.appointment_whatsapp, name="appointment_whatsapp"),
    path("schedule/print/", views.schedule_print, name="schedule_print"),

    path("patients/", views.patient_list, name="patient_list"),
    path("patients/new/", views.patient_form, name="patient_new"),
    path("patients/search/", views.patient_search, name="patient_search"),
    path("patients/<int:pk>/", views.patient_detail, name="patient_detail"),
    path("patients/<int:pk>/edit/", views.patient_form, name="patient_edit"),
    path("patients/<int:patient_pk>/certificate/", views.certificate_new, name="certificate_new"),
    path("patients/<int:patient_pk>/course/", views.course_new, name="course_new"),
    path("courses/<int:pk>/", views.course_detail, name="course_detail"),
    path("courses/<int:pk>/close/", views.course_close, name="course_close"),

    path("cash/", views.sale_list, name="sale_list"),
    path("cash/new/", views.sale_new, name="sale_new"),
    path("cash/<int:pk>/", views.sale_detail, name="sale_detail"),
    path("cash/<int:pk>/refund/", views.sale_refund, name="sale_refund"),
    path("cash/<int:pk>/debt-pay/", views.debt_pay, name="debt_pay"),
    path("cash/close/", views.shift_close, name="shift_close"),
    path("debts/", views.debt_list, name="debt_list"),
    path("stock/", views_stock.stock, name="stock"),
    path("stock/moves/", views_stock.stock_moves, name="stock_moves"),
    path("stock/receipts/new/", views_stock.receipt_new, name="receipt_new"),
    path("stock/receipts/<int:pk>/", views_stock.receipt_detail, name="receipt_detail"),
    path("stock/receipts/<int:pk>/pay/", views_stock.receipt_pay, name="receipt_pay"),
    path("stock/adjust/", views_stock.adjustment_new, name="adjustment_new"),
    path("appointments/<int:pk>/materials/", views_stock.appointment_materials, name="appointment_materials"),
    path("appointments/<int:pk>/materials/cancel/", views_stock.appointment_materials_cancel,
         name="appointment_materials_cancel"),
    path("expenses/", views_stock.expenses, name="expenses"),
    path("expenses/<int:pk>/cancel/", views_stock.expense_cancel, name="expense_cancel"),
    path("reports/profit/", views_finance.profit_report, name="profit_report"),
    path("reports/profit/export/", views_finance.profit_export, name="profit_export"),
    path("reports/profit/<slug:section>/", views_finance.profit_detail, name="profit_detail"),

    path("certificates/<int:pk>/", views.certificate_print, name="certificate_print"),

    path("reports/", views.reports, name="reports"),
    path("reports/export/", views.reports_export, name="reports_export"),
    path("backups/", views.backups_page, name="backups"),
    path("log/", views.audit_log, name="audit_log"),

    path("settings/", admin.site.urls),
    path("favicon.ico", RedirectView.as_view(url="/static/clinic/icon.png", permanent=True)),
    # Статика отдаётся самим Django: программа работает только на этом компьютере.
    re_path(r"^static/(?P<path>.*)$", static_serve, {"insecure": True}),
]
