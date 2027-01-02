package com.sangam.app.network

import android.app.Activity
import android.content.Context
import com.android.billingclient.api.AcknowledgePurchaseParams
import com.android.billingclient.api.BillingClient
import com.android.billingclient.api.BillingClientStateListener
import com.android.billingclient.api.BillingFlowParams
import com.android.billingclient.api.BillingResult
import com.android.billingclient.api.ConsumeParams
import com.android.billingclient.api.PendingPurchasesParams
import com.android.billingclient.api.ProductDetails
import com.android.billingclient.api.Purchase
import com.android.billingclient.api.QueryProductDetailsParams
import com.android.billingclient.api.QueryPurchasesParams
import com.android.billingclient.api.acknowledgePurchase
import com.android.billingclient.api.consumePurchase
import com.android.billingclient.api.queryProductDetails
import com.android.billingclient.api.queryPurchasesAsync
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/** Product ids must match `PLANS` in `backend/app/core/billing.py`. */
data class StorePlan(
    val productId: String,
    val subscription: Boolean,
)

val STORE_PLANS = listOf(
    StorePlan("pilot", subscription = false),
    StorePlan("personal", subscription = true),
    StorePlan("vyapar", subscription = true),
    StorePlan("udyog", subscription = true),
    StorePlan("enterprise", subscription = true),
)

class PlayBilling(
    context: Context,
    onPurchases: (BillingResult, List<Purchase>?) -> Unit,
) {
    private val client: BillingClient = BillingClient.newBuilder(context.applicationContext)
        .setListener { result, purchases -> onPurchases(result, purchases) }
        .enablePendingPurchases(
            PendingPurchasesParams.newBuilder().enableOneTimeProducts().build()
        )
        .build()

    suspend fun connect() {
        if (client.isReady) return
        suspendCancellableCoroutine { cont ->
            client.startConnection(object : BillingClientStateListener {
                override fun onBillingSetupFinished(result: BillingResult) {
                    if (!cont.isActive) return
                    if (result.responseCode == BillingClient.BillingResponseCode.OK) {
                        cont.resume(Unit)
                    } else {
                        cont.resumeWithException(
                            IllegalStateException(result.debugMessage.ifBlank { "Play Billing is unavailable" })
                        )
                    }
                }

                override fun onBillingServiceDisconnected() = Unit
            })
        }
    }

    suspend fun queryPlans(): List<ProductDetails> {
        connect()
        val products = STORE_PLANS.map { plan ->
            QueryProductDetailsParams.Product.newBuilder()
                .setProductId(plan.productId)
                .setProductType(
                    if (plan.subscription) BillingClient.ProductType.SUBS
                    else BillingClient.ProductType.INAPP
                )
                .build()
        }
        val result = client.queryProductDetails(
            QueryProductDetailsParams.newBuilder().setProductList(products).build()
        )
        if (result.billingResult.responseCode != BillingClient.BillingResponseCode.OK) {
            throw IllegalStateException(
                result.billingResult.debugMessage.ifBlank { "Could not load Play plans" }
            )
        }
        return result.productDetailsList.orEmpty()
    }

    fun launch(activity: Activity, details: ProductDetails): BillingResult {
        val product = BillingFlowParams.ProductDetailsParams.newBuilder()
            .setProductDetails(details)
        if (details.productType == BillingClient.ProductType.SUBS) {
            val offer = details.subscriptionOfferDetails?.firstOrNull()?.offerToken
                ?: return BillingResult.newBuilder()
                    .setResponseCode(BillingClient.BillingResponseCode.DEVELOPER_ERROR)
                    .setDebugMessage("No subscription offer for ${details.productId}")
                    .build()
            product.setOfferToken(offer)
        }
        return client.launchBillingFlow(
            activity,
            BillingFlowParams.newBuilder()
                .setProductDetailsParamsList(listOf(product.build()))
                .build(),
        )
    }

    suspend fun ownedPurchases(): List<Purchase> {
        connect()
        val found = mutableListOf<Purchase>()
        for (type in listOf(BillingClient.ProductType.SUBS, BillingClient.ProductType.INAPP)) {
            val result = client.queryPurchasesAsync(
                QueryPurchasesParams.newBuilder().setProductType(type).build()
            )
            if (result.billingResult.responseCode == BillingClient.BillingResponseCode.OK) {
                found += result.purchasesList
            }
        }
        return found
    }

    suspend fun finish(purchase: Purchase) {
        connect()
        val productId = purchase.products.firstOrNull().orEmpty()
        val subscription = STORE_PLANS.firstOrNull { it.productId == productId }?.subscription ?: true
        if (subscription) {
            if (purchase.isAcknowledged) return
            val result = client.acknowledgePurchase(
                AcknowledgePurchaseParams.newBuilder().setPurchaseToken(purchase.purchaseToken).build()
            )
            if (result.responseCode != BillingClient.BillingResponseCode.OK &&
                result.responseCode != BillingClient.BillingResponseCode.ITEM_ALREADY_OWNED
            ) {
                throw IllegalStateException(result.debugMessage.ifBlank { "Could not acknowledge the Play purchase" })
            }
        } else {
            val result = client.consumePurchase(
                ConsumeParams.newBuilder().setPurchaseToken(purchase.purchaseToken).build()
            )
            if (result.billingResult.responseCode != BillingClient.BillingResponseCode.OK &&
                result.billingResult.responseCode != BillingClient.BillingResponseCode.ITEM_NOT_OWNED
            ) {
                throw IllegalStateException(
                    result.billingResult.debugMessage.ifBlank { "Could not finish the Play purchase" }
                )
            }
        }
    }

    fun end() {
        if (client.isReady) client.endConnection()
    }
}

fun Purchase.paidProductId(): String? =
    products.firstOrNull()?.takeIf { purchaseState == Purchase.PurchaseState.PURCHASED }
