from __future__ import annotations

from django.urls import path

from assets import views

app_name = "assets"

urlpatterns = [
    path("classify/", views.ClassificationReviewView.as_view(), name="classification_review"),
    path("choose/", views.ChooseEquipmentView.as_view(), name="choose_equipment"),
    path("", views.AssetListView.as_view(), name="asset_list"),
    path("add/", views.AssetCreateView.as_view(), name="asset_create"),
    path("types/", views.AssetTypeListView.as_view(), name="asset_type_list"),
    path("types/add/", views.AssetTypeCreateView.as_view(), name="asset_type_create"),
    path("types/<int:pk>/edit/", views.AssetTypeUpdateView.as_view(), name="asset_type_update"),
    path("types/<int:pk>/delete/", views.AssetTypeDeleteView.as_view(), name="asset_type_delete"),
    path("<int:pk>/", views.AssetDetailView.as_view(), name="asset_detail"),
    path("<int:pk>/link-purchase/", views.LinkEquipmentPurchaseView.as_view(), name="link_purchase"),
    path("<int:pk>/receipt/", views.EquipmentReceiptView.as_view(), name="asset_receipt"),
    path("<int:pk>/receipts/<int:transaction_pk>/", views.EquipmentReceiptView.as_view(), name="transaction_receipt"),
    path("<int:pk>/edit/", views.AssetUpdateView.as_view(), name="asset_update"),
    path("<int:pk>/delete/", views.AssetDeleteView.as_view(), name="asset_delete"),
]
