from django.urls import path

from apps.integrations import views

urlpatterns = [
    path("erpnext/inbox/", views.InboxListView.as_view(), name="integrations-erpnext-inbox"),
    path("erpnext/inbox/<int:pk>/", views.InboxDetailView.as_view(), name="integrations-erpnext-message"),
    path("erpnext/inbox/<int:pk>/approve/", views.ApproveMessage.as_view(), name="integrations-erpnext-approve"),
    path("erpnext/inbox/<int:pk>/reject/", views.RejectMessage.as_view(), name="integrations-erpnext-reject"),
    path("erpnext/inbox/<int:pk>/retry/", views.RetryMessage.as_view(), name="integrations-erpnext-retry"),
    path("erpnext/inbox/approve/", views.BulkApprove.as_view(), name="integrations-erpnext-bulk"),
    path("privileges/", views.ErpnextPrivilegeView.as_view(), name="integrations-privileges"),
]
