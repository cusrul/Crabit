package com.example.crabit_watch_app

import android.app.Activity
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ApplicationInfo
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.OpenableColumns
import android.util.Base64
import android.util.Log
import androidx.core.content.ContextCompat
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

class WorkshopUsbDfu(
    activity: Activity,
    messenger: BinaryMessenger,
    private val requestLoader: (((Uri?) -> Unit) -> Unit)? = null,
) : MethodChannel.MethodCallHandler, WorkshopUsbChannelHandler {
    private val context = activity.applicationContext
    private val usb = context.getSystemService(Context.USB_SERVICE) as UsbManager
    private val main = Handler(Looper.getMainLooper())
    private val executor: ExecutorService = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "crabit-usb-dfu").apply { isDaemon = true }
    }
    private val channel = MethodChannel(messenger, CHANNEL).apply {
        setMethodCallHandler(this@WorkshopUsbDfu)
    }
    private val busy = AtomicBoolean(false)
    private val random = SecureRandom()
    private val receiverLock = Any()
    private val permissionAction = "${context.packageName}.workshop_usb.PERMISSION"
    private val debugBuild = workshopDfuDebugBuild(context.applicationInfo.flags)
    private val sessionLock = Any()

    @Volatile private var closed = false
    @Volatile private var permissionWaiter: ArrayBlockingQueue<Boolean>? = null
    @Volatile private var permissionDeviceName: String? = null
    @Volatile private var receiverRegistered = false
    @Volatile private var phase = Phase.IDLE
    @Volatile private var pinned: Pin? = null
    @Volatile private var entryAttempted = false
    @Volatile private var leaveIssued = false
    @Volatile private var bridgeUncertain = false
    @Volatile private var bw16Loader: ByteArray? = null
    private var stagedRelease: AndroidWorkshopRelease? = null
    private val releasePlans = OneShotReleasePlan<OtgPlan>()
    private var approvedRomPlan: RomRecoveryPlan? = null
    private var romAbortIssued = false
    private var updateFailed = false
    private var verifiedPair: Pair<String, Bw16PairPin>? = null
    private val labTrace = A7LabTrace(SystemClock::elapsedRealtime)
    private var labEraseTrace: A7LabTrace? = null
    private var labCapturingErase = false
    private var labBaseline: Pair<String, A7LabSnapshot>? = null
    private var labComparison: A7LabSnapshot? = null
    private var labEraseArmed = false
    private var labEraseSummary = "none"

    private data class OtgPlan(
        val release: AndroidWorkshopRelease,
        val target: Pin,
        val confirmation: OtgReleaseConfirmation,
        val writeApp: Boolean,
        val writePair: Boolean,
    )

    private data class RomAttachment(val name: String, val id: Int)
    private data class RomRecoveryPlan(
        val release: AndroidWorkshopRelease,
        val attachment: RomAttachment,
        val token: String,
    )

    private val permissionReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action != permissionAction) return
            val device = intent.usbDeviceExtra()
            val waiter = permissionWaiter ?: return
            val expected = permissionDeviceName
            if (device != null && expected != null && device.deviceName != expected) return
            waiter.offer(intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false))
        }
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (WorkshopUsbMethods.access(call.method, debugBuild)) {
            WorkshopUsbMethods.Access.NOT_IMPLEMENTED -> {
                result.notImplemented()
                return
            }
            WorkshopUsbMethods.Access.DEBUG_ONLY -> {
                result.error("debug_only", "此诊断仅在 Debug 版可用", null)
                return
            }
            WorkshopUsbMethods.Access.ALLOWED -> Unit
        }
        if (closed) {
            result.error("cancelled", "页面已关闭", null)
            return
        }
        if (!busy.compareAndSet(false, true)) {
            result.error("busy", "上一次 USB 操作尚未结束", null)
            return
        }
        val answered = AtomicBoolean(false)
        fun finish(
            value: Map<String, Any>?,
            code: String? = null,
            message: String? = null,
            extra: Map<String, Any>? = null,
        ) {
            if (!answered.compareAndSet(false, true)) return
            val details = if (code == null) {
                null
            } else {
                linkedMapOf<String, Any>(
                    "entry_attempted" to entryAttempted,
                    "leave_issued" to leaveIssued,
                    "return_blocked" to (phase == Phase.UNCERTAIN),
                ).apply { if (extra != null) putAll(extra) }
            }
            main.post {
                busy.set(false)
                if (closed) return@post
                if (code == null) {
                    result.success(value)
                } else {
                    result.error(code, message, details)
                }
            }
        }
        try {
            executor.execute {
                try {
                    if (call.method != "writeRelease") releasePlans.pending = null
                    if (call.method != "writeRomRecovery") approvedRomPlan = null
                    if (updateFailed && call.method in MODE_METHODS) {
                        throw DfuFailure("update_stopped", "写入已停止；本次会话仅允许只读检查")
                    }
                    val value = when (call.method) {
                        "probe" -> probe()
                        "probeSilent" -> probe(requestPermission = false)
                        "dfuCommandProbe" -> dfuCommandProbe()
                        "enterDfu" -> enterDfu(call)
                        "qualifyA7Read" -> qualifyA7Read(call)
                        "pickBw16Loader" -> pickBw16Loader()
                        "bw16RamPreflight" -> bw16RamPreflight(call)
                        "stageRelease" -> stageRelease(call)
                        "stageReleaseBytes" -> stageReleaseBytes(call)
                        "stagePublicRelease" -> stagePublicRelease(call)
                        "planRelease" -> planRelease(call)
                        "writeRelease" -> writeRelease(call)
                        "planRomRecovery" -> planRomRecovery(call)
                        "writeRomRecovery" -> writeRomRecovery(call)
                        "abortRomDownload" -> abortRomDownload(call)
                        "a7LabBaseline" -> labSnapshot(call, compare = false)
                        "a7LabCompare" -> labSnapshot(call, compare = true)
                        "a7LabErase" -> labErase(call)
                        "a7LabReport" -> labReport()
                        else -> returnNormal()
                    }
                    finish(value)
                } catch (failure: Bw16Failure) {
                    if (!failure.retrySafe) bridgeUncertain = true
                    finish(null, failure.code, failure.message, failureDetails(failure))
                } catch (failure: DfuFailure) {
                    if (call.method in LAB_METHODS) labTrace.add("${call.method} stopped code=${failure.code}: ${failure.message}")
                    finish(null, failure.code, failure.message)
                } catch (error: Exception) {
                    if (call.method in LAB_METHODS) labTrace.add("${call.method} stopped: ${error.javaClass.simpleName}")
                    finish(null, "operation_failed", error.message ?: "USB 操作失败")
                }
            }
        } catch (_: RejectedExecutionException) {
            finish(null, "cancelled", "页面已关闭")
        }
    }

    override fun close() {
        closed = true
        permissionWaiter?.offer(false)
        unregisterPermissionReceiver()
        executor.shutdownNow()
        channel.setMethodCallHandler(null)
    }

    private fun probe(requestPermission: Boolean = true): Map<String, Any> {
        ensureActive()
        rejectBridgeUncertain()
        if (dfuDevices().isNotEmpty()) {
            if (debugBuild) inspectEnumeratedDfu()
            throw DfuFailure("dfu_present", "检测到 STM32 ROM DFU 设备；请先断开它")
        }
        val target = uniqueCdc(null)
        ensurePermission(target, requestPermission)
        val device = uniqueCdc(target.deviceName)
        val connection = open(device)
        var claimedControl = false
        var claimedData = false
        var pipe: CdcPipe? = null
        try {
            val serial = readSerial(device, connection)
            val found = findCdcPipe(device)
            pipe = found
            if (!connection.claimInterface(found.control, true)) {
                throw DfuFailure("claim_failed", "无法占用 CDC 控制接口")
            }
            claimedControl = true
            if (!connection.claimInterface(found.data, true)) {
                throw DfuFailure("claim_failed", "无法占用 CDC 数据接口")
            }
            claimedData = true
            setControlLines(connection, found)
            drain(connection, found.input)
            proveNormalMode(connection, found, device.deviceName)
            drain(connection, found.input)
            val info = readInfo(connection, found, device.deviceName)
            requireA7Layout(info)
            readProtocol(connection, found, device.deviceName)
            verifyCdcUnchanged(connection, device.deviceName, serial)
            val pin = Pin(serial, info.layout, info.build)
            val prior = synchronized(sessionLock) { phase to pinned }
            // A successful read-only probe can only reach here in normal
            // mode. If this session had entered DFU (or a leave was already
            // issued), require the same identity before closing the session.
            // A rejected probe never reaches this block, so it cannot erase
            // the evidence that a mode transition was attempted.
            if (prior.first == Phase.ENTERED ||
                prior.first == Phase.UNCERTAIN ||
                leaveIssued
            ) {
                val expected = prior.second
                    ?: throw DfuFailure("not_checked", "没有可核对的会话身份")
                if (pin.serial != expected.serial ||
                    pin.layout != expected.layout ||
                    pin.build != expected.build
                ) {
                    throw DfuFailure("identity_mismatch", "返回后的手表身份或版本与会话不一致")
                }
                synchronized(sessionLock) {
                    pinned = pin
                    phase = Phase.RETURNED
                    entryAttempted = false
                    leaveIssued = false
                }
                return linkedMapOf(
                    "serial" to serial,
                    "scheme" to info.scheme,
                    "layout" to info.layout.toInt(),
                    "build_id" to info.build,
                    "phase" to "returned",
                )
            }
            setChecked(pin)
            return linkedMapOf(
                "serial" to serial,
                "scheme" to info.scheme,
                "layout" to info.layout.toInt(),
                "build_id" to info.build,
                "phase" to "checked",
            )
        } finally {
            pipe?.let { found ->
                if (claimedData) runCatching { connection.releaseInterface(found.data) }
                if (claimedControl) runCatching { connection.releaseInterface(found.control) }
            }
            connection.close()
        }
    }

    // Debug-only follow-up to a ROM observation. Even an idle ROM is not a
    // valid CDC probe: do not create a pin or make an unowned session returnable.
    private fun inspectEnumeratedDfu(): Nothing {
        if (cdcDevices().isNotEmpty()) {
            throw DfuFailure("ambiguous_device", "同时检测到正常 CDC 和 ROM DFU，未读取状态")
        }
        val target = singleDfu()
        ensurePermission(target)
        val device = uniqueDfu(target.deviceName)
        val connection = open(device)
        try {
            val serial = readSerial(device, connection)
            val expected = synchronized(sessionLock) { pinned?.serial }
            if (expected != null && serial != expected) {
                throw DfuFailure("dfu_identity_mismatch", "ROM DFU 序列号与会话不一致")
            }
            val iface = findDfuInterface(device)
            verifyDfuProfile(device, iface)
            if (!connection.claimInterface(iface, true)) {
                throw DfuFailure("claim_failed", "无法占用 ROM DFU 接口")
            }
            try {
                requireDfuIdle(UsbDfuTransport(connection), iface.id, observeError = true)
                throw DfuFailure("dfu_present", "ROM DFU $serial 已处于 dfuIDLE；未发送返回请求")
            } finally {
                runCatching { connection.releaseInterface(iface) }
            }
        } finally {
            connection.close()
        }
    }

    private fun pickLocalFile(): Uri {
        ensureActive()
        val request = requestLoader
            ?: bw16Fail("loader_picker_unavailable", "当前 Activity 不提供本地文件选择")
        val picked = ArrayBlockingQueue<LoaderPick>(1)
        try {
            main.post { request { uri -> picked.offer(LoaderPick(uri)) } }
        } catch (error: Exception) {
            bw16Fail("loader_picker_failed", error.message ?: "无法打开系统文件选择器")
        }
        val result = try {
            picked.poll(LOADER_PICK_TIMEOUT_MS, TimeUnit.MILLISECONDS)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            bw16Fail("cancelled", "页面已关闭")
        } ?: bw16Fail("loader_picker_timeout", "等待本地文件选择超时")
        val uri = result.uri ?: bw16Fail("loader_picker_cancelled", "未选择本地文件")
        ensureActive()
        return uri
    }

    private fun pickBw16Loader(): Map<String, Any> {
        val uri = pickLocalFile()
        val name = displayName(uri) ?: "BW16 loader"
        val bytes = readLoader(uri)
        if (!bw16LoaderMatches(bytes)) {
            val code = if (bytes.size != PINNED_BW16_LOADER.length) {
                "loader_length_mismatch"
            } else {
                "loader_hash_mismatch"
            }
            bw16Fail(code, "加载器长度或 SHA-256 与批准的 930712…20b55 不一致")
        }
        bw16Loader = bytes
        return linkedMapOf(
            "file_name" to name,
            "sha256" to PINNED_BW16_LOADER.sha256,
            "length" to PINNED_BW16_LOADER.length,
            "address" to PINNED_BW16_LOADER.address,
        )
    }

    private fun stageRelease(call: MethodCall): Map<String, Any> {
        stagedRelease = null
        val tag = call.argument<String>("tag")
            ?: throw DfuFailure("bad_arguments", "需要明确的本地 release tag")
        val sha = call.argument<String>("manifest_sha256")
            ?: throw DfuFailure("bad_arguments", "需要可信清单 SHA-256")
        val input = context.contentResolver.openInputStream(pickLocalFile())
            ?: throw DfuFailure("release_open_failed", "无法读取所选更新包")
        val release = input.use { AndroidWorkshopRelease.load(it, tag, sha) }
        stagedRelease = release
        return mapOf("tag" to release.tag, "manifest_sha256" to release.manifestSha256, "build_id" to release.buildId)
    }

    private fun stageReleaseBytes(call: MethodCall): Map<String, Any> {
        stagedRelease = null
        val tag = call.argument<String>("tag")
            ?: throw DfuFailure("bad_arguments", "需要明确的本地 release tag")
        val sha = call.argument<String>("manifest_sha256")
            ?: throw DfuFailure("bad_arguments", "需要可信清单 SHA-256")
        val encoded = call.argument<String>("zip_b64")
            ?: throw DfuFailure("bad_arguments", "需要后端返回的固件包")
        val bytes = try {
            Base64.decode(encoded, Base64.DEFAULT)
        } catch (_: IllegalArgumentException) {
            throw DfuFailure("release_bad_zip", "后端固件包不是有效的 base64")
        }
        if (bytes.size > MAX_RELEASE_ZIP_BYTES) {
            throw DfuFailure("release_too_large", "后端固件包超出大小上限")
        }
        val release = ByteArrayInputStream(bytes).use {
            AndroidWorkshopRelease.load(it, tag, sha)
        }
        stagedRelease = release
        return mapOf("tag" to release.tag, "manifest_sha256" to release.manifestSha256, "build_id" to release.buildId)
    }

    private fun stagePublicRelease(call: MethodCall): Map<String, Any> {
        releasePlans.pending = null
        approvedRomPlan = null
        stagedRelease = null
        val tag = call.argument<String>("tag")
            ?: throw DfuFailure("bad_arguments", "需要公开 release tag")
        val sha = call.argument<String>("manifest_sha256")
            ?: throw DfuFailure("bad_arguments", "需要清单 SHA-256")
        val key = try {
            context.assets.open("public-firmware/publisher.der").use { it.readPublicReleaseBytes(256) }
        } catch (_: java.io.IOException) {
            throw DfuFailure("publisher_unconfigured", "当前 App 未配置可信的公开固件发布公钥")
        }
        val release = AndroidWorkshopRelease.loadPublic(tag, sha, key, PublicReleaseCache(context.cacheDir)::read)
        val loader = readBundledBw16Loader(open = { context.assets.open(BW16_LOADER_ASSET) })
            ?: throw DfuFailure("loader_not_selected", "缺少已验证的内置 BW16 加载器")
        bw16Loader = loader
        stagedRelease = release
        return mapOf("tag" to release.tag, "manifest_sha256" to release.manifestSha256, "build_id" to release.buildId)
    }

    private fun planRelease(call: MethodCall): Map<String, Any> {
        releasePlans.pending = null
        if (updateFailed) throw DfuFailure("update_stopped", "本次会话的写入已停止，不提供重试")
        rejectBridgeUncertain()
        rejectPreexistingDfu()
        if (entryAttempted || leaveIssued || phase == Phase.ENTERED || phase == Phase.UNCERTAIN) {
            throw DfuFailure("dfu_active", "模式切换未结束；不能生成更新计划")
        }
        val release = stagedRelease?.takeIf {
            it.tag == call.argument<String>("tag") && it.manifestSha256 == call.argument<String>("manifest_sha256")
        } ?: throw DfuFailure("not_staged", "未校验此 release")
        probe()
        val target = checkNotNull(pinned)
        val writeApp = target.build != release.buildId
        val writePair = release.needsPairWrite(verifiedPair == (target.serial to release.pairPin))
        if (writePair && bw16Loader?.let(::bw16LoaderMatches) != true) {
            bw16Loader = readBundledBw16Loader(open = { context.assets.open(BW16_LOADER_ASSET) })
        }
        val blocked = when {
            target.build == "unknown" -> "无法确认当前构建号"
            writePair && bw16Loader?.let(::bw16LoaderMatches) != true -> "缺少已校验的 BW16 RAM loader；两个芯片都不会写"
            else -> null
        }
        val token = if (blocked == null && (writeApp || writePair)) newNonce() + newNonce() else ""
        val scope = linkedMapOf(
            "serial" to target.serial, "layout" to target.layout.toInt(),
            "current_build" to target.build, "target_build" to release.buildId,
            "app" to if (writeApp) "write" else "skip", "bw16" to if (writePair) "write" else "skip",
        )
        if (token.isNotEmpty()) {
            val confirmation = OtgReleaseConfirmation(
                token, release.tag, release.manifestSha256, scope.takeIf { release.publicRelease },
            )
            releasePlans.pending = OtgPlan(release, target, confirmation, writeApp, writePair)
        }
        return linkedMapOf<String, Any>(
            "token" to token, "tag" to release.tag, "manifest_sha256" to release.manifestSha256,
            "blocked" to blocked.orEmpty(),
        ).apply { putAll(scope) }
    }

    private fun writeRelease(call: MethodCall): Map<String, Any> {
        val plan = releasePlans.consume {
            !updateFailed && it.confirmation.matches(call.arguments as? Map<*, *>, stagedRelease === it.release)
        } ?: throw DfuFailure("plan_not_approved", "确认的固件、手表或写入范围与有效计划不一致")
        val release = plan.release
        val pin = requireChecked(plan.target)
        val pair = if (plan.writePair) release.preparePair() else null
        if (release.publicRelease && pair != null) {
            bw16Loader = readBundledBw16Loader(open = { context.assets.open(BW16_LOADER_ASSET) })
        }
        if (pair != null && bw16Loader?.let(::bw16LoaderMatches) != true) {
            throw DfuFailure("loader_not_selected", "缺少已验证的加载器；两个芯片都不会写")
        }
        fun args(target: Pin) = MethodCall("writeRelease", mapOf(
            "serial" to target.serial, "layout" to target.layout, "build_id" to target.build,
        ))
        val expected = if (plan.writeApp) pin.copy(build = release.buildId) else pin
        var appOutcome = "skipped"
        try {
            if (plan.writeApp) {
                appOutcome = "started"
                enterDfu(args(pin)) { device, connection, iface ->
                    val transport = verifiedA7DfuTransport(device, connection, iface, pin)
                    A7AppTransaction(release.appPayload(), release.appPin, transport, transport::proveSession).run()
                    emptyMap()
                }
                appOutcome = "flash_verified"
                returnNormal(expected)
                appOutcome = "verified"
            }
            if (pair != null) {
                bw16RamPreflight(args(expected), pair)
                verifiedPair = expected.serial to release.pairPin
            }
        } catch (failure: Exception) {
            updateFailed = true
            if (entryAttempted) synchronized(sessionLock) { phase = Phase.UNCERTAIN }
            val message = "STM32: $appOutcome；${failure.message ?: "更新中止"}。不会自动重试或恢复。"
            if (failure is Bw16Failure) {
                throw Bw16Failure(failure.code, message, failure.outcomes, failure.pairOutcomes)
            }
            val code = when (failure) {
                is A7TransactionFailure -> failure.code
                is DfuFailure -> failure.code
                else -> "update_failed"
            }
            throw DfuFailure(code, message)
        }
        return mapOf(
            "serial" to pin.serial, "tag" to release.tag, "app" to appOutcome,
            "bw16" to if (pair != null) "checksums_verified_bridge_exited" else "skipped",
        )
    }

    private fun planRomRecovery(call: MethodCall): Map<String, Any> {
        val release = stagedRelease?.takeIf {
            it.tag == call.argument<String>("tag") && it.manifestSha256 == call.argument<String>("manifest_sha256")
        } ?: throw DfuFailure("not_staged", "未校验此 release")
        release.requireRomRecoverySource()
        val serial = A7EnrolledRomRecovery.SERIAL
        A7EnrolledRomRecovery.requireEnrollment(serial, release.tag, release.manifestSha256)
        if (bw16Loader?.let(::bw16LoaderMatches) != true) {
            throw DfuFailure("loader_not_selected", "请先选择已校验的 BW16 RAM 加载器；两个芯片都不会写")
        }
        val attachment = withEnrolledRom(release, null) { current, _, transport, _ ->
            val baseline = transport.read(A7Layout.BASE, A7Layout.FLASH_END - A7Layout.BASE)
            val page = A7Layout.PAGE_BYTES
            val regions = listOf(
                Triple("flash", A7Layout.BASE, A7Layout.FLASH_END),
                Triple("resident", A7Layout.BASE, A7Layout.COMMIT),
                Triple("identity", A7Layout.IDENTITY, A7Layout.IDENTITY + page),
                Triple("store", A7Layout.STORE, A7Layout.SETTINGS),
                Triple("settings", A7Layout.SETTINGS, A7Layout.FLASH_END),
            )
            for ((label, start, end) in regions) {
                val digest = a7Sha256(baseline.copyOfRange(start - A7Layout.BASE, end - A7Layout.BASE))
                Log.d("crabit_a7", "ROM pre-write baseline: $label sha256=$digest")
            }
            current
        }
        val token = newNonce() + newNonce()
        approvedRomPlan = RomRecoveryPlan(release, attachment, token)
        return mapOf(
            "token" to token, "tag" to release.tag, "manifest_sha256" to release.manifestSha256,
            "serial" to serial, "target_build" to release.buildId, "app" to "write", "bw16" to "write",
            "blocked" to "",
        )
    }

    private fun writeRomRecovery(call: MethodCall): Map<String, Any> {
        val plan = approvedRomPlan
        approvedRomPlan = null
        if (plan == null || call.argument<String>("token") != plan.token ||
            call.argument<String>("tag") != plan.release.tag ||
            call.argument<String>("manifest_sha256") != plan.release.manifestSha256
        ) {
            throw DfuFailure("plan_not_approved", "缺少与设备和固件一致的 ROM 恢复计划")
        }
        val release = plan.release
        val target = Pin(A7EnrolledRomRecovery.SERIAL, A7_LAYOUT, release.buildId)
        val payload = release.appPayload()
        val pair = release.preparePair()
        if (bw16Loader?.let(::bw16LoaderMatches) != true) {
            throw DfuFailure("loader_not_selected", "缺少已校验的 BW16 RAM 加载器；两个芯片都不会写")
        }
        var outcome = "not_started"
        try {
            withEnrolledRom(release, plan.attachment) { _, wire, transport, proveLayout ->
                val guarded = object : A7Transport by transport {
                    override fun erase(page: Int) {
                        outcome = "started"
                        transport.erase(page)
                    }

                    override fun program(start: Int, data: ByteArray) {
                        if (start == A7Layout.COMMIT) proveLayout()
                        transport.program(start, data)
                    }
                }
                A7AppTransaction(payload, release.appPin, guarded, transport::proveSession).run()
                proveLayout()
                outcome = "flash_verified"
                transport.proveSession()
                DfuLeave(
                    wire, 0, clock = SystemClock::elapsedRealtime, pause = ::sleep,
                    onLeaveDispatched = {
                        transport.proveSession()
                        latchLeaveIssued()
                    },
                ).execute()
            }
            waitForNormalMode(target)
            outcome = "verified"
            bw16RamPreflight(
                MethodCall("writeRomRecovery", mapOf(
                    "serial" to target.serial, "layout" to target.layout, "build_id" to target.build,
                )),
                pair,
            )
            verifiedPair = target.serial to release.pairPin
        } catch (failure: Exception) {
            updateFailed = true
            if (outcome != "not_started" && outcome != "verified") {
                synchronized(sessionLock) { phase = Phase.UNCERTAIN }
            }
            val message = "STM32: $outcome；${failure.message ?: "恢复中止"}。不会自动重试。"
            if (failure is Bw16Failure) {
                throw Bw16Failure(failure.code, message, failure.outcomes, failure.pairOutcomes)
            }
            val code = when (failure) {
                is A7TransactionFailure -> failure.code
                is DfuFailure -> failure.code
                else -> "rom_recovery_failed"
            }
            throw DfuFailure(code, message)
        }
        return mapOf(
            "serial" to target.serial, "tag" to release.tag, "app" to outcome,
            "bw16" to "checksums_verified_bridge_exited",
        )
    }

    private fun <T> withEnrolledRom(
        release: AndroidWorkshopRelease,
        expected: RomAttachment?,
        action: (RomAttachment, UsbDfuTransport, A7DfuSeTransport, () -> Unit) -> T,
    ): T = withEnrolledRomLink(release, expected) { attachment, serial, iface, wire, requireSession ->
        requireDfuIdle(wire, iface, observeError = false)
        val transport = A7DfuSeTransport(
            wire, iface, A7Layout.PAGE_BYTES, requireSession, SystemClock::elapsedRealtime, ::sleep,
            trace = { message -> Log.d("crabit_a7", "enrolled ROM: $message") },
        )
        fun proveLayout() {
            A7EnrolledRomRecovery.prove(serial, release.tag, release.manifestSha256, transport::read)
        }
        try {
            proveLayout()
        } catch (failure: DfuFailure) {
            // A failed plan never gains a token. Get independent reference
            // digests only if all preceding wire operations completed.
            if (expected == null && failure.code == "rom_layout_mismatch") {
                val regions = listOf(
                    Triple("identity", A7Layout.IDENTITY, A7Layout.PAGE_BYTES),
                    Triple("store", A7Layout.STORE, A7Layout.SETTINGS - A7Layout.STORE),
                    Triple("settings", A7Layout.SETTINGS, A7Layout.FLASH_END - A7Layout.SETTINGS),
                )
                for ((label, address, size) in regions) {
                    val observed = transport.read(address, size)
                    Log.d("crabit_a7", "blocked ROM plan: $label length=$size sha256=${a7Sha256(observed)}")
                }
                for (page in listOf(0, 1, 117, 126, 127)) {
                    val observed = transport.readPageFromBase(page)
                    Log.d("crabit_a7", "blocked ROM plan: base-relative page=$page sha256=${a7Sha256(observed)}")
                }
            }
            throw failure
        }
        action(attachment, wire, transport, ::proveLayout)
    }

    private fun abortRomDownload(call: MethodCall): Map<String, Any> {
        if (romAbortIssued) throw DfuFailure("abort_already_issued", "本会话已发送过一次 ABORT")
        val release = stagedRelease?.takeIf {
            it.tag == call.argument<String>("tag") && it.manifestSha256 == call.argument<String>("manifest_sha256")
        } ?: throw DfuFailure("not_staged", "未校验此 release")
        return withEnrolledRomLink(release, null) { _, serial, iface, wire, requireSession ->
            abortEnrolledRomDownload(wire, iface, requireSession) {
                romAbortIssued = true
                Log.d("crabit_a7", "enrolled ROM: dispatch explicit one-shot DFU_ABORT ($serial)")
            }
            Log.d("crabit_a7", "enrolled ROM: GETSTATE after explicit ABORT = 2")
            mapOf("serial" to serial, "state" to DfuProtocol.DFU_IDLE)
        }
    }

    private fun labSerial(call: MethodCall): String =
        call.argument<String>("serial")?.uppercase()?.takeIf(SERIAL_PATTERN::matches)
            ?: throw DfuFailure("lab_serial", "请输入测试目标的 12 位序列号")

    private fun labEvent(message: String) {
        labTrace.add(message)
        if (labCapturingErase) labEraseTrace?.add(message)
    }

    private fun labSnapshot(call: MethodCall, compare: Boolean): Map<String, Any> {
        val serial = labSerial(call)
        val before = labBaseline?.takeIf { it.first == serial }?.second
        if (compare && before == null) throw DfuFailure("lab_baseline_missing", "当前会话没有这块表的基线")
        if (!compare) labEraseArmed = false
        val snapshot = withLabRom(serial) { transport ->
            A7LabSnapshot.from(transport.read(A7Layout.BASE, A7Layout.FLASH_END - A7Layout.BASE))
        }
        val changes = if (compare) checkNotNull(before).changedPages(snapshot) else emptyList()
        if (compare) {
            labComparison = snapshot
        } else {
            labBaseline = serial to snapshot
            labComparison = null
            labEraseArmed = true
        }
        labTrace.add("snapshot ${if (compare) "compare" else "baseline"} sha256=${snapshot.flashSha256} changed=$changes")
        return mapOf("serial" to serial, "flash_sha256" to snapshot.flashSha256, "changed_pages" to changes)
    }

    private fun labErase(call: MethodCall): Map<String, Any> {
        val serial = labSerial(call)
        val page = call.argument<Int>("page") ?: -1
        val suppliedSha = call.argument<String>("baseline_sha256").orEmpty()
        val profile = call.argument<String>("profile")
        val floor = when (profile) {
            "rom" -> 0L
            "guard50" -> 50L
            else -> throw DfuFailure("lab_profile", "测试时序配置无效，未擦除")
        }
        val baseline = labBaseline?.takeIf { labEraseArmed && it.first == serial }?.second
            ?: throw DfuFailure("lab_baseline_missing", "请先读取此表的新基线；每个基线只允许一次实验")
        val file = File(context.filesDir, "a7-otg-lab-fixture-v1.txt")
        if (!file.isFile || file.length() !in 1..256) {
            throw DfuFailure("lab_fixture_missing", "没有登记可牺牲测试表，未擦除")
        }
        val fixture = A7LabFixture.parse(file.readText())
        fixture.requireTarget(serial, page, suppliedSha, baseline.flashSha256)
        labEraseArmed = false
        return withLabRom(serial, floor) { transport ->
            val initial = A7LabSnapshot.from(transport.read(A7Layout.BASE, A7Layout.FLASH_END - A7Layout.BASE))
            fixture.requireTarget(serial, page, suppliedSha, initial.flashSha256)
            val address = A7Layout.BASE + page * A7Layout.PAGE_BYTES
            val pageBefore = initial.pages[page]
            val blankPage = a7Sha256(ByteArray(A7Layout.PAGE_BYTES) { 0xff.toByte() })
            if (pageBefore == blankPage) throw DfuFailure("lab_already_blank", "测试页已空；请重建专用基线，未擦除")
            labEraseSummary = "serial=$serial page=$page profile=$profile erase_dispatched_or_uncertain"
            labEraseTrace = A7LabTrace(SystemClock::elapsedRealtime, maxChars = 24_000)
            labCapturingErase = true
            labEvent("single experiment $labEraseSummary baseline=${initial.flashSha256} page_before=$pageBefore")
            val blank = try {
                transport.erase(page)
                val pageAfter = a7Sha256(transport.read(address, A7Layout.PAGE_BYTES))
                if (pageAfter != blankPage) throw DfuFailure("lab_erase_readback", "擦除后测试页并非全 FF；已停止")
                true
            } catch (failure: Exception) {
                updateFailed = true
                labEraseSummary += " stopped"
                labEvent("experiment stopped: ${failure.message}")
                throw failure
            } finally {
                labCapturingErase = false
            }
            labEraseSummary = "serial=$serial page=$page profile=$profile blank=$blank"
            mapOf("serial" to serial, "page" to page, "profile" to checkNotNull(profile), "blank" to blank)
        }
    }

    private fun <T> withLabRom(
        serial: String,
        floor: Long = 0,
        action: (A7DfuSeTransport) -> T,
    ): T {
        ensureActive()
        rejectBridgeUncertain()
        if (cdcDevices().isNotEmpty()) throw DfuFailure("lab_needs_rom", "只接管已进入 ROM DFU 的设备，不自动切换模式")
        val selected = singleDfu()
        ensurePermission(selected)
        val device = uniqueDfu(selected.deviceName)
        val connection = open(device)
        var claimed: UsbInterface? = null
        var topology = ""
        fun requireSession() {
            ensureActive()
            val devices = usb.deviceList.values
            val current = devices.map { "${it.vendorId}:${it.productId}@${it.deviceName}#${it.deviceId}" }
                .sorted().joinToString(",")
            if (topology != current) {
                topology = current
                labEvent("usb topology=$topology")
            }
            val live = uniqueDfu(device.deviceName)
            if (live.deviceId != device.deviceId || live.deviceId != selected.deviceId ||
                !usb.hasPermission(live) || cdcDevices().isNotEmpty()
            ) throw DfuFailure("lab_attachment_changed", "USB 设备或权限已改变")
        }
        try {
            requireSession()
            if (readSerial(device, connection) != serial) throw DfuFailure("lab_identity", "ROM 序列号不匹配")
            val iface = findDfuInterface(device)
            verifyDfuProfile(device, iface)
            if (!connection.claimInterface(iface, true)) throw DfuFailure("claim_failed", "无法占用 ROM DFU 接口")
            claimed = iface
            val raw = connection.rawDescriptors
            val alt = ByteArray(1)
            if (raw == null || !isStatusClearRomProfile(raw) ||
                connection.controlTransfer(0x81, 0x0a, 0, iface.id, alt, 1, CONTROL_TIMEOUT_MS) != 1 ||
                alt[0] != 0.toByte()
            ) throw DfuFailure("dfu_profile", "未确认 A7 ROM 描述符和内部 Flash 接口")
            requireSession()
            val useNative = A7LabNative.available && connection.fileDescriptor >= 0
            labTrace.add("lab serial=$serial native_getstatus=$useNative erase_busy_floor_ms=$floor")
            val standard = UsbDfuTransport(connection)
            val wire = object : DfuControlTransport {
                override fun controlTransfer(
                    requestType: Int, request: Int, value: Int, index: Int,
                    buffer: ByteArray?, length: Int, timeoutMs: Int,
                ): Int {
                    if (useNative && requestType == DfuProtocol.BM_CLASS_IN &&
                        request == DfuProtocol.DFU_GETSTATUS && value == 0 && index == 0 && length == 6
                    ) {
                        val result = A7LabNative.getStatus(connection.fileDescriptor, checkNotNull(buffer), timeoutMs)
                        if (result < 0) labEvent("native GETSTATUS errno=${-result}")
                        return result
                    }
                    return standard.controlTransfer(requestType, request, value, index, buffer, length, timeoutMs)
                }
            }
            requireDfuIdle(wire, iface.id, observeError = false)
            val transport = A7DfuSeTransport(
                wire, iface.id, A7Layout.PAGE_BYTES, ::requireSession, SystemClock::elapsedRealtime, ::sleep,
                trace = ::labEvent, eraseBusyFloorMs = floor,
            )
            return action(transport)
        } finally {
            claimed?.let { runCatching { connection.releaseInterface(it) } }
            connection.close()
        }
    }

    private fun labReport(): Map<String, Any> {
        val pkg = context.packageManager.getPackageInfo(context.packageName, 0)
        val apk = MessageDigest.getInstance("SHA-256")
        File(context.applicationInfo.sourceDir).inputStream().buffered().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                apk.update(buffer, 0, n)
            }
        }
        val report = buildString {
            appendLine("Crabit A7 OTG Debug diagnostic v1")
            appendLine("app=${context.packageName} version=${pkg.versionName} base_apk_sha256=${apk.digest().joinToString("") { "%02x".format(it) }}")
            appendLine("host=${Build.MANUFACTURER} ${Build.MODEL} Android=${Build.VERSION.RELEASE} sdk=${Build.VERSION.SDK_INT}")
            appendLine("erase=$labEraseSummary")
            val (serial, baseline) = labBaseline ?: ("" to null)
            if (baseline != null) {
                appendLine("baseline serial=$serial sha256=${baseline.flashSha256}")
                baseline.pages.forEachIndexed { page, sha -> appendLine("baseline page=$page sha256=$sha") }
                labComparison?.let { after ->
                    appendLine("comparison sha256=${after.flashSha256}")
                    baseline.changedPages(after).forEach { page -> appendLine("changed page=$page sha256=${after.pages[page]}") }
                }
            }
            appendLine("USB timeline (Android elapsed realtime; raw errno only for native GETSTATUS):")
            appendLine(labTrace.render())
            labEraseTrace?.let {
                appendLine("Preserved single-page experiment window:")
                append(it.render())
            }
        }
        return mapOf("report" to report)
    }

    private fun <T> withEnrolledRomLink(
        release: AndroidWorkshopRelease,
        expected: RomAttachment?,
        action: (RomAttachment, String, Int, UsbDfuTransport, () -> Unit) -> T,
    ): T {
        ensureActive()
        rejectBridgeUncertain()
        if (entryAttempted || leaveIssued || phase == Phase.ENTERED || phase == Phase.UNCERTAIN ||
            cdcDevices().isNotEmpty()
        ) {
            throw DfuFailure("rom_session_blocked", "仅允许接管没有 CDC 和未决交接的单一 ROM DFU")
        }
        val dfu = singleDfu()
        val attachment = RomAttachment(dfu.deviceName, dfu.deviceId)
        if (expected != null && attachment != expected) {
            throw DfuFailure("rom_attachment_changed", "ROM 连接已改变；未发送写入")
        }
        if (expected == null) ensurePermission(dfu)
        fun requireSession() {
            ensureActive()
            val live = uniqueDfu(attachment.name)
            if (live.deviceId != attachment.id || !usb.hasPermission(live) ||
                cdcDevices().isNotEmpty() || leaveIssued
            ) {
                throw DfuFailure("rom_attachment_changed", "已登记 ROM 会话不再有效")
            }
        }
        requireSession()
        val current = uniqueDfu(attachment.name)
        val connection = open(current)
        var claimed: UsbInterface? = null
        try {
            val serial = readSerial(current, connection)
            A7EnrolledRomRecovery.requireEnrollment(serial, release.tag, release.manifestSha256)
            val iface = findDfuInterface(current)
            if (!connection.claimInterface(iface, true)) {
                throw DfuFailure("claim_failed", "无法占用 ROM DFU 接口")
            }
            claimed = iface
            verifyDfuProfile(current, iface)
            val raw = connection.rawDescriptors
            val alt = ByteArray(1)
            requireSession()
            if (raw == null || !isStatusClearRomProfile(raw) ||
                connection.controlTransfer(0x81, 0x0a, 0, iface.id, alt, 1, CONTROL_TIMEOUT_MS) != 1 ||
                alt[0] != 0.toByte()
            ) {
                throw DfuFailure("dfu_profile", "未确认 A7 ROM 的原始描述符和活动内部 Flash 接口")
            }
            requireSession()
            return action(attachment, serial, iface.id, UsbDfuTransport(connection), ::requireSession)
        } finally {
            claimed?.let { runCatching { connection.releaseInterface(it) } }
            connection.close()
        }
    }

    private fun bw16RamPreflight(call: MethodCall, pair: Bw16PairTransaction? = null): Map<String, Any> {
        ensureActive()
        val requested = pinFromCall(call)
        val pin = requirePreflightPin(requested)
        if (bridgeUncertain) {
            throw Bw16Failure(
                "bridge_state_uncertain",
                "上一次桥接结果不确定；未打开 USB。安全恢复需要重启 App，并可能需要操作手表实体按键或断开/恢复供电",
                Bw16Outcomes(bridgeExit = "not_confirmed"),
            )
        }
        val loader = bw16Loader?.copyOf()
            ?: bw16Fail("loader_not_selected", "请先选择并校验本地 BW16 加载器")
        if (!bw16LoaderMatches(loader)) {
            bw16Loader = null
            bw16Fail("loader_hash_mismatch", "已选加载器与批准 SHA-256 不一致")
        }
        val preflight = Bw16Preflight(
            loaderBytes = loader,
            precondition = {
                ensureActive()
                if (bridgeUncertain) {
                    throw Bw16Failure(
                        "bridge_state_uncertain",
                        "上一次桥接结果不确定；未打开 USB。安全恢复需要重启 App，并可能需要操作手表实体按键或断开/恢复供电",
                        Bw16Outcomes(bridgeExit = "not_confirmed"),
                    )
                }
                val active = synchronized(sessionLock) { phase }
                if (active == Phase.ENTERED ||
                    active == Phase.UNCERTAIN ||
                    entryAttempted ||
                    leaveIssued
                ) {
                    throw Bw16Failure(
                        "dfu_active",
                        "DFU 会话或模式切换未结束；未打开 USB",
                        Bw16Outcomes(),
                    )
                }
                try {
                    rejectPreexistingDfu()
                } catch (failure: DfuFailure) {
                    throw Bw16Failure(
                        "dfu_present",
                        failure.message ?: "检测到 ROM DFU",
                        Bw16Outcomes(),
                    )
                }
                if (!bw16LoaderMatches(loader)) {
                    throw Bw16Failure(
                        "loader_hash_mismatch",
                        "加载器在预检前发生变化",
                        Bw16Outcomes(),
                    )
                }
            },
            linkFactory = { openBw16Link(pin) },
        )
        val result = if (pair == null) preflight.run() else preflight.runPair(pair).first
        bridgeUncertain = false
        return linkedMapOf(
            "phase" to "preflight_passed",
            "serial" to result.target.serial,
            "scheme" to result.target.scheme,
            "layout" to result.target.layout.toInt(),
            "build_id" to result.target.build,
            "loader_sha256" to result.loader.sha256,
            "loader_length" to result.loader.length,
            "loader_address" to result.loader.address,
            "baud" to result.baud,
            "ram_outcome" to result.outcomes.ram,
            "bridge_enter_outcome" to result.outcomes.bridgeEnter,
            "bridge_exit_outcome" to result.outcomes.bridgeExit,
            "retry_safe" to true,
        )
    }

    private fun openBw16Link(pin: Pin): Bw16Link {
        try {
            ensureActive()
            rejectPreexistingDfu()
            val target = uniqueCdc(null)
            ensurePermission(target)
            val device = uniqueCdc(target.deviceName)
            val connection = open(device)
            var claimedControl = false
            var claimedData = false
            var closedLink = false
            var pipe: CdcPipe? = null
            val closeLink = {
                if (!closedLink) {
                    closedLink = true
                    pipe?.let { found ->
                        if (claimedData) runCatching { connection.releaseInterface(found.data) }
                        if (claimedControl) runCatching { connection.releaseInterface(found.control) }
                    }
                    connection.close()
                }
            }
            try {
                val serial = readSerial(device, connection)
                if (serial != pin.serial) {
                    throw DfuFailure("serial_mismatch", "USB 序列号与已固定的手表不一致")
                }
                val found = findCdcPipe(device)
                pipe = found
                if (!connection.claimInterface(found.control, true)) {
                    throw DfuFailure("claim_failed", "无法占用 CDC 控制接口")
                }
                claimedControl = true
                if (!connection.claimInterface(found.data, true)) {
                    throw DfuFailure("claim_failed", "无法占用 CDC 数据接口")
                }
                claimedData = true
                drain(connection, found.input)
                val info = readInfo(connection, found, device.deviceName)
                requireA7Layout(info)
                if (info.layout != pin.layout || info.build != pin.build) {
                    throw DfuFailure("identity_mismatch", "手表布局或版本与已固定的信息不一致")
                }
                verifyCdcUnchanged(connection, device.deviceName, serial)
                val transport = UsbBw16Transport(connection, found, device.deviceName)
                return Bw16Link(
                    target = Bw16Target(serial, info.scheme, info.layout, info.build),
                    transport = transport,
                    identityCertain = {
                        if (closedLink) {
                            false
                        } else {
                            val watches = cdcDevices()
                            watches.size == 1 &&
                                watches.single().deviceName == device.deviceName &&
                                usb.hasPermission(watches.single()) &&
                                runCatching {
                                    readSerial(watches.single(), connection)
                                }.getOrNull() == serial
                        }
                    },
                    close = closeLink,
                )
            } catch (error: Exception) {
                closeLink()
                throw error
            }
        } catch (failure: Bw16Failure) {
            throw failure
        } catch (failure: DfuFailure) {
            throw Bw16Failure(
                failure.code,
                failure.message ?: "无法打开手表 USB",
                Bw16Outcomes(),
            )
        }
    }

    private fun requirePreflightPin(requested: Pin): Pin {
        val current = pinned
        if (current == null) {
            throw DfuFailure("not_checked", "请先只读检查并固定手表身份")
        }
        val active = synchronized(sessionLock) { phase }
        if (active == Phase.ENTERED || active == Phase.UNCERTAIN || entryAttempted || leaveIssued) {
            throw DfuFailure("dfu_active", "DFU 会话期间不执行 BW16 预检")
        }
        if (active != Phase.CHECKED && active != Phase.RETURNED) {
            throw DfuFailure("not_checked", "请先只读检查并固定手表身份")
        }
        if (current != requested) {
            throw DfuFailure("identity_mismatch", "会话身份与已固定的手表不一致")
        }
        return current
    }

    private fun rejectBridgeUncertain() {
        if (bridgeUncertain) {
            throw DfuFailure(
                "bridge_state_uncertain",
                "上一次 BW16 桥接结果不确定；未打开 USB。安全恢复需要重启 App，并可能需要操作手表实体按键或断开/恢复供电",
            )
        }
    }

    private fun failureDetails(failure: Bw16Failure): Map<String, Any> = linkedMapOf(
        "ram_outcome" to failure.outcomes.ram,
        "bridge_enter_outcome" to failure.outcomes.bridgeEnter,
        "bridge_exit_outcome" to failure.outcomes.bridgeExit,
        "retry_safe" to (!updateFailed && failure.retrySafe),
    ).apply {
        failure.pairOutcomes?.let {
            put("pair_phase", it.phase)
            put("erase_may_have_started", it.eraseMayHaveStarted)
            put("checksums_verified", it.checksumsVerified)
        }
    }

    private fun displayName(uri: Uri): String? = try {
        context.contentResolver.query(
            uri,
            arrayOf(OpenableColumns.DISPLAY_NAME),
            null,
            null,
            null,
        )?.use { cursor ->
            if (cursor.moveToFirst() && !cursor.isNull(0)) cursor.getString(0) else null
        }
    } catch (_: Exception) {
        null
    }

    private fun readLoader(uri: Uri): ByteArray = try {
        val input = context.contentResolver.openInputStream(uri)
            ?: bw16Fail("loader_open_failed", "无法打开所选加载器文件")
        input.use { stream ->
            val output = ByteArrayOutputStream()
            val buffer = ByteArray(4096)
            while (true) {
                val read = stream.read(buffer)
                if (read < 0) break
                if (read == 0) continue
                if (output.size() + read > PINNED_BW16_LOADER.length) {
                    bw16Fail("loader_length_mismatch", "所选文件超过固定加载器长度")
                }
                output.write(buffer, 0, read)
            }
            output.toByteArray()
        }
    } catch (failure: Bw16Failure) {
        throw failure
    } catch (error: Exception) {
        bw16Fail("loader_read_failed", error.message ?: "无法读取所选加载器文件")
    }

    private fun bw16Fail(code: String, message: String): Nothing =
        throw Bw16Failure(code, message, Bw16Outcomes())

    private data class LoaderPick(val uri: Uri?)

    private inner class UsbBw16Transport(
        private val connection: UsbDeviceConnection,
        private val pipe: CdcPipe,
        private val deviceName: String,
    ) : Bw16Transport {
        private val buffer = ByteArray(CDC_PACKET_SIZE)
        private var position = 0
        private var length = 0

        override fun readByte(timeoutMs: Int): Int {
            if (position >= length) {
                if (!isPresent()) return -1
                val read = connection.bulkTransfer(
                    pipe.input,
                    buffer,
                    buffer.size,
                    timeoutMs,
                )
                if (read <= 0) return -1
                position = 0
                length = read
            }
            return buffer[position++].toInt() and 0xFF
        }

        override fun write(data: ByteArray) {
            var offset = 0
            val deadline = SystemClock.elapsedRealtime() + BW16_WRITE_TIMEOUT_MS
            while (offset < data.size) {
                ensureActive()
                if (SystemClock.elapsedRealtime() >= deadline) {
                    throw DfuFailure("write_timeout", "写入 BW16 数据超时")
                }
                val sent = connection.bulkTransfer(
                    pipe.output,
                    data,
                    offset,
                    data.size - offset,
                    IO_SLICE_MS,
                )
                if (sent > 0) {
                    offset += sent
                } else if (!isPresent()) {
                    throw DfuFailure("device_missing", "手表已断开")
                }
            }
        }

        override fun writeFlashFrame(data: ByteArray) {
            ensureActive()
            if (!isPresent()) throw DfuFailure("device_missing", "手表已断开")
            val sent = connection.bulkTransfer(
                pipe.output, data, 0, data.size, BW16_WRITE_TIMEOUT_MS.toInt(),
            )
            if (sent != data.size || !isPresent()) {
                throw DfuFailure("flash_frame_unconfirmed", "BW16 Flash 帧未完整确认，已停止")
            }
        }

        override fun resetInput() {
            drain(connection, pipe.input)
        }

        override fun setLineCoding(baud: Int) {
            val payload = ByteArray(7)
            payload[0] = (baud and 0xFF).toByte()
            payload[1] = ((baud ushr 8) and 0xFF).toByte()
            payload[2] = ((baud ushr 16) and 0xFF).toByte()
            payload[3] = ((baud ushr 24) and 0xFF).toByte()
            payload[4] = 0
            payload[5] = 0
            payload[6] = 8
            val result = connection.controlTransfer(
                DfuProtocol.BM_CLASS_OUT,
                CDC_SET_LINE_CODING,
                0,
                pipe.control.id,
                payload,
                payload.size,
                CONTROL_TIMEOUT_MS,
            )
            if (result < 0) throw DfuFailure("line_coding_failed", "无法设置 $baud CDC 线编码")
        }

        override fun setControlLines(dtr: Boolean, rts: Boolean) {
            val value = (if (dtr) 1 else 0) or (if (rts) 2 else 0)
            val result = connection.controlTransfer(
                DfuProtocol.BM_CLASS_OUT,
                CDC_SET_CONTROL_LINE_STATE,
                value,
                pipe.control.id,
                ByteArray(0),
                0,
                CONTROL_TIMEOUT_MS,
            )
            if (result < 0) throw DfuFailure("control_line_failed", "无法设置 CDC 控制线")
        }

        override fun setBreak(asserted: Boolean) {
            val result = connection.controlTransfer(
                DfuProtocol.BM_CLASS_OUT,
                CDC_SEND_BREAK,
                if (asserted) 0xFFFF else 0,
                pipe.control.id,
                ByteArray(0),
                0,
                CONTROL_TIMEOUT_MS,
            )
            if (result < 0) throw DfuFailure("break_failed", "无法切换 CDC BREAK")
        }

        override fun isPresent(): Boolean = devicePresent(deviceName, STM32_VID, CDC_PID)
    }

    /**
     * Debug-only, read-only DfuSe command timing probe for an already-enumerated
     * ROM. It never clears status, erases, programs, leaves or resets. Each
     * variant sends only SET_ADDRESS; a variant that does not return to
     * dfuIDLE ends the probe.
     */
    private fun dfuCommandProbe(): Map<String, Any> {
        if (cdcDevices().isNotEmpty()) {
            throw DfuFailure("normal_mode", "手表当前在正常模式；此探测只针对已枚举的 ROM DFU")
        }
        val dfu = singleDfu()
        ensurePermission(dfu)
        val current = uniqueDfu(dfu.deviceName)
        val connection = open(current)
        var claimed = false
        try {
            val serial = readSerial(current, connection)
            val iface = findDfuInterface(current)
            if (!connection.claimInterface(iface, true)) {
                throw DfuFailure("claim_failed", "无法占用 ROM DFU 接口")
            }
            claimed = true
            verifyDfuProfile(current, iface)
            val raw = connection.rawDescriptors
            if (raw == null || !isStatusClearRomProfile(raw)) {
                throw DfuFailure("dfu_profile", "未确认 ROM 描述符")
            }
            val initialStateBytes = ByteArray(1)
            val initialStateLength = connection.controlTransfer(
                0xA1, 0x05, 0, iface.id, initialStateBytes, 1, 1_000,
            )
            val initialState =
                if (initialStateLength == 1) initialStateBytes[0].toInt() and 0xff else -1
            var abortedToIdle = false
            if (initialState != DfuProtocol.DFU_IDLE) {
                // A failed GETSTATUS can leave the ROM in dfuDNLOAD-IDLE. One
                // ABORT is non-mutating and is the only recovery request this
                // probe may send; dfuERROR is never cleared.
                if (initialState == DfuProtocol.DFU_ERROR ||
                    initialState !in setOf(3, 4, 5, 6, 9)
                ) {
                    throw DfuFailure(
                        "dfu_state",
                        "ROM DFU 状态为 $initialState，拒绝在未知或错误状态上探测",
                    )
                }
                connection.controlTransfer(
                    0x21, 0x06, 0, iface.id, ByteArray(0), 0, 1_000,
                )
                val after = ByteArray(1)
                val afterLength = connection.controlTransfer(
                    0xA1, 0x05, 0, iface.id, after, 1, 1_000,
                )
                abortedToIdle = afterLength == 1 &&
                    (after[0].toInt() and 0xff) == DfuProtocol.DFU_IDLE
                if (!abortedToIdle) {
                    throw DfuFailure("dfu_state", "单次 ABORT 后未回到 dfuIDLE；未发送其它请求")
                }
            }
            fun command(opcode: Int, address: Int): ByteArray = byteArrayOf(
                opcode.toByte(), address.toByte(), (address ushr 8).toByte(),
                (address ushr 16).toByte(), (address ushr 24).toByte(),
            )
            fun out(request: Int, value: Int, data: ByteArray, timeout: Int) =
                connection.controlTransfer(0x21, request, value, iface.id, data, data.size, timeout)
            fun int(request: Int, value: Int, data: ByteArray, timeout: Int) =
                connection.controlTransfer(0xA1, request, value, iface.id, data, data.size, timeout)
            val variants = mutableListOf<Map<String, Any>>()
            val timings = listOf(
                Triple("no_delay_1s", 0L, 1_000),
                Triple("delay_10ms_5s", 10L, 5_000),
                Triple("delay_100ms_5s", 100L, 5_000),
            )
            for ((label, delay, timeout) in timings) {
                val sent = out(0x01, 0, command(0x21, A7Layout.BASE), 1_000)
                if (delay > 0) sleep(delay)
                val status = ByteArray(6)
                val got = int(0x03, 0, status, timeout)
                val dwell = if (got == 6) {
                    (status[1].toInt() and 0xff) or
                        ((status[2].toInt() and 0xff) shl 8) or
                        ((status[3].toInt() and 0xff) shl 16)
                } else {
                    0
                }
                if (dwell > 0) sleep(dwell.toLong())
                val second = ByteArray(6)
                val gotSecond = if (got == 6) int(0x03, 0, second, timeout) else -1
                val abort = out(0x06, 0, ByteArray(0), 1_000)
                val stateBytes = ByteArray(1)
                val stateLen = int(0x05, 0, stateBytes, 1_000)
                val state = if (stateLen == 1) stateBytes[0].toInt() and 0xff else -1
                variants += linkedMapOf(
                    "label" to label,
                    "set_address_length" to sent,
                    "get_status_length" to got,
                    "status_hex" to status.joinToString("") { "%02x".format(it) },
                    "poll_ms" to dwell,
                    "get_status_length_2" to gotSecond,
                    "status_hex_2" to second.joinToString("") { "%02x".format(it) },
                    "abort_length" to abort,
                    "state_length" to stateLen,
                    "state" to state,
                )
                if (got != 6 || gotSecond != 6 || stateLen != 1 ||
                    state != DfuProtocol.DFU_IDLE
                ) break
            }
            val pages = mutableListOf<Map<String, Any>>()
            if (variants.last()["get_status_length"] == 6 && variants.last()["state"] == DfuProtocol.DFU_IDLE) {
                for (address in listOf(A7Layout.COMMIT, A7Layout.APP)) {
                    val sent = out(0x01, 0, command(0x21, address), 1_000)
                    var settled = -1
                    for (attempt in 0 until 16) {
                        val status = ByteArray(6)
                        if (int(0x03, 0, status, 5_000) != 6) break
                        val state = status[4].toInt() and 0xff
                        val dwell = (status[1].toInt() and 0xff) or
                            ((status[2].toInt() and 0xff) shl 8) or
                            ((status[3].toInt() and 0xff) shl 16)
                        settled = state
                        if (state == DfuProtocol.DFU_DNLOAD_IDLE) break
                        if (state != DfuProtocol.DFU_DNBUSY) break
                        sleep(dwell.toLong().coerceAtLeast(1))
                    }
                    val abortBefore = out(0x06, 0, ByteArray(0), 1_000)
                    val readyBytes = ByteArray(1)
                    val readyLength = int(0x05, 0, readyBytes, 1_000)
                    val ready = abortBefore == 0 && readyLength == 1 &&
                        (readyBytes[0].toInt() and 0xff) == DfuProtocol.DFU_IDLE
                    val data = ByteArray(A7Layout.PAGE_BYTES)
                    val upload = if (settled == DfuProtocol.DFU_DNLOAD_IDLE && ready) {
                        int(0x02, 2, data, 2_000)
                    } else {
                        -1
                    }
                    val abort = out(0x06, 0, ByteArray(0), 1_000)
                    val stateBytes = ByteArray(1)
                    val stateLen = int(0x05, 0, stateBytes, 1_000)
                    pages += linkedMapOf(
                        "address" to "0x%08X".format(address),
                        "set_address_length" to sent,
                        "settled_state" to settled,
                        "abort_before_upload" to abortBefore,
                        "ready_state" to if (readyLength == 1) readyBytes[0].toInt() and 0xff else -1,
                        "upload_length" to upload,
                        "sha256" to if (upload == data.size) a7Sha256(data) else "",
                        "erased" to (upload == data.size && data.all { it == 0xFF.toByte() }),
                        "abort_length" to abort,
                        "state_length" to stateLen,
                        "state" to if (stateLen == 1) stateBytes[0].toInt() and 0xff else -1,
                    )
                    if (upload != data.size || stateLen != 1 ||
                        (stateBytes[0].toInt() and 0xff) != DfuProtocol.DFU_IDLE
                    ) break
                }
            }
            return linkedMapOf(
                "serial" to serial,
                "mode" to "rom-dfu",
                "initial_state" to initialState,
                "aborted_to_idle" to abortedToIdle,
                "variants" to variants,
                "pages" to pages,
            )
        } finally {
            if (claimed) runCatching { connection.releaseInterface(findDfuInterface(current)) }
            connection.close()
        }
    }

    // Debug qualification uses independent references from the installed release.
    // It does not accept candidate-release bytes as evidence about the current watch.
    private fun qualifyA7Read(call: MethodCall): Map<String, Any> {
        val pin = pinFromCall(call)
        val first = call.argument<String>("first_page_sha256")
        val second = call.argument<String>("second_page_sha256")
        if (pin.build == "unknown" || first == null || second == null ||
            !SHA256_PATTERN.matches(first) || !SHA256_PATTERN.matches(second) || first == second
        ) {
            throw DfuFailure("bad_arguments", "需要同一已安装版本的两个不同 App 页摘要")
        }
        return try {
            enterDfu(call) { device, connection, iface ->
                val transport = verifiedA7DfuTransport(device, connection, iface, pin)
                val a = a7Sha256(transport.read(A7Layout.APP, A7Layout.PAGE_BYTES))
                if (a != first) throw DfuFailure("a7_read_mismatch", "A7 首个 App 页回读与已安装版本不符")
                val b = a7Sha256(transport.read(A7Layout.APP + A7Layout.PAGE_BYTES, A7Layout.PAGE_BYTES))
                if (b != second) throw DfuFailure("a7_read_mismatch", "A7 第二个 App 页回读与已安装版本不符")
                mapOf("first_page_sha256" to a, "second_page_sha256" to b, "a7_read_verified" to true)
            }
        } catch (error: Exception) {
            if (entryAttempted) synchronized(sessionLock) { phase = Phase.UNCERTAIN }
            throw error
        }
    }

    private fun verifiedA7DfuTransport(
        device: UsbDevice,
        connection: UsbDeviceConnection,
        iface: UsbInterface,
        pin: Pin,
    ): A7DfuSeTransport {
        verifyDfuProfile(device, iface)
        fun requireSession() {
            ensureActive()
            val attached = uniqueDfu(device.deviceName)
            if (attached.deviceId != device.deviceId || !usb.hasPermission(attached) ||
                cdcDevices().isNotEmpty() ||
                !synchronized(sessionLock) { pinned == pin && phase == Phase.ENTERED && entryAttempted && !leaveIssued }
            ) {
                throw DfuFailure("identity_changed", "已验证的 A7 ROM 会话不再有效")
            }
        }
        requireSession()
        val raw = connection.rawDescriptors
        if (raw == null || !isStatusClearRomProfile(raw) || readSerial(device, connection) != pin.serial) {
            throw DfuFailure("dfu_profile", "未确认 A7 ROM 的身份和原始描述符")
        }
        requireSession()
        val alt = ByteArray(1)
        if (connection.controlTransfer(0x81, 0x0a, 0, iface.id, alt, 1, CONTROL_TIMEOUT_MS) != 1 ||
            alt[0] != 0.toByte()
        ) {
            throw DfuFailure("dfu_profile", "未确认 A7 ROM 的活动内部 Flash 接口")
        }
        requireSession()
        return A7DfuSeTransport(
            usb = UsbDfuTransport(connection), interfaceId = iface.id, transferBytes = 2048,
            requireSession = ::requireSession, nowMs = SystemClock::elapsedRealtime, pauseMs = ::sleep,
            trace = { message ->
                if (Log.isLoggable("crabit_a7", Log.DEBUG)) Log.d("crabit_a7", message)
            },
        )
    }

    private fun enterDfu(
        call: MethodCall,
        afterIdle: ((UsbDevice, UsbDeviceConnection, UsbInterface) -> Map<String, Any>)? = null,
    ): Map<String, Any> {
        ensureActive()
        rejectBridgeUncertain()
        val requested = pinFromCall(call)
        val pin = requireChecked(requested)
        rejectPreexistingDfu()
        val target = uniqueCdc(null)
        ensurePermission(target)
        val device = uniqueCdc(target.deviceName)
        val connection = open(device)
        var claimedControl = false
        var claimedData = false
        var pipe: CdcPipe? = null
        try {
            val serial = readSerial(device, connection)
            if (serial != pin.serial) {
                throw DfuFailure("serial_mismatch", "USB 序列号与会话不一致")
            }
            val found = findCdcPipe(device)
            pipe = found
            if (!connection.claimInterface(found.control, true)) {
                throw DfuFailure("claim_failed", "无法占用 CDC 控制接口")
            }
            claimedControl = true
            if (!connection.claimInterface(found.data, true)) {
                throw DfuFailure("claim_failed", "无法占用 CDC 数据接口")
            }
            claimedData = true
            setControlLines(connection, found)
            drain(connection, found.input)
            proveNormalMode(connection, found, device.deviceName)
            drain(connection, found.input)
            val info = readInfo(connection, found, device.deviceName)
            requireA7Layout(info)
            if (info.layout != pin.layout || info.build != pin.build) {
                throw DfuFailure("identity_mismatch", "手表布局或版本与已固定的信息不一致")
            }
            readProtocol(connection, found, device.deviceName)
            stopBleForHandoff(connection, found, device.deviceName)
            verifyCdcUnchanged(connection, device.deviceName, serial)
            rejectPreexistingDfu()
            val nonce = newNonce()
            writeFully(
                connection,
                found.output,
                "CRABIT:DFU:ARM $nonce\n".toByteArray(Charsets.US_ASCII),
                SystemClock.elapsedRealtime() + IO_TIMEOUT_MS,
            )
            readArmed(connection, found.input, device.deviceName, nonce)
            verifyCdcUnchanged(connection, device.deviceName, serial)
            rejectPreexistingDfu()
            entryAttempted = true
            writeFully(
                connection,
                found.output,
                "CRABIT:DFU:ENTER $nonce\n".toByteArray(Charsets.US_ASCII),
                SystemClock.elapsedRealtime() + IO_TIMEOUT_MS,
            )
            observeDfuEntry(device.deviceName)
        } finally {
            pipe?.let { found ->
                if (claimedData) runCatching { connection.releaseInterface(found.data) }
                if (claimedControl) runCatching { connection.releaseInterface(found.control) }
            }
            connection.close()
        }

        val dfu = singleDfu()
        val authorized = try {
            ensurePermission(dfu)
            true
        } catch (failure: DfuFailure) {
            if (failure.code == "permission_denied" || failure.code == "permission_timeout") {
                false
            } else {
                throw failure
            }
        }
        synchronized(sessionLock) { phase = Phase.ENTERED }
        if (!authorized) {
            if (afterIdle != null) {
                synchronized(sessionLock) { phase = Phase.UNCERTAIN }
                throw DfuFailure("unverified_dfu", "没有 ROM DFU 授权；未读取 Flash，也不会发送返回命令")
            }
            return linkedMapOf(
                "serial" to pin.serial,
                "layout" to pin.layout.toInt(),
                "build_id" to pin.build,
                "phase" to "entered_unverified",
                "dfu_permission" to false,
            )
        }
        val deviceAfter = uniqueDfu(dfu.deviceName)
        val dfuConnection = open(deviceAfter)
        var claimedDfu = false
        val romStatusCleared: Boolean
        val extra: Map<String, Any>
        try {
            val dfuSerial = readSerial(deviceAfter, dfuConnection)
            if (dfuSerial != pin.serial) {
                throw DfuFailure("dfu_identity_mismatch", "ROM DFU 序列号与会话不一致")
            }
            val iface = findDfuInterface(deviceAfter)
            if (!dfuConnection.claimInterface(iface, true)) {
                throw DfuFailure("claim_failed", "无法占用 ROM DFU 接口")
            }
            claimedDfu = true
            verifyDfuProfile(deviceAfter, iface)
            romStatusCleared = DfuRomPrepare(UsbDfuTransport(dfuConnection)) {
                val stillAttached = uniqueDfu(deviceAfter.deviceName)
                val raw = dfuConnection.rawDescriptors
                if (readSerial(stillAttached, dfuConnection) != pin.serial ||
                    cdcDevices().isNotEmpty() ||
                    raw == null || !isStatusClearRomProfile(raw)
                ) {
                    throw DfuFailure("dfu_profile", "ROM DFU 描述符或身份不匹配，未清除状态")
                }
            }.execute()
            extra = afterIdle?.invoke(deviceAfter, dfuConnection, iface).orEmpty()
        } catch (failure: Exception) {
            synchronized(sessionLock) { phase = Phase.UNCERTAIN }
            throw failure
        } finally {
            if (claimedDfu) runCatching { dfuConnection.releaseInterface(findDfuInterface(deviceAfter)) }
            dfuConnection.close()
        }
        return linkedMapOf(
            "serial" to pin.serial,
            "layout" to pin.layout.toInt(),
            "build_id" to pin.build,
            "phase" to "entered",
            "dfu_permission" to true,
            "rom_status_cleared" to romStatusCleared,
        ) + extra
    }

    private fun returnNormal(expected: Pin? = null): Map<String, Any> {
        ensureActive()
        val pin = requireReturnable()
        val dfu = singleDfu()
        ensurePermission(dfu)
        val current = uniqueDfu(dfu.deviceName)
        val connection = open(current)
        var claimedInterface: UsbInterface? = null
        try {
            val serial = readSerial(current, connection)
            if (serial != pin.serial) {
                throw DfuFailure("dfu_identity_mismatch", "ROM DFU 序列号与会话不一致")
            }
            val iface = findDfuInterface(current)
            if (!connection.claimInterface(iface, true)) {
                throw DfuFailure("claim_failed", "无法占用 ROM DFU 接口")
            }
            claimedInterface = iface
            verifyDfuProfile(current, iface)
            requireDfuIdle(UsbDfuTransport(connection), iface.id, observeError = false)
            val leave = DfuLeave(
                UsbDfuTransport(connection),
                iface.id,
                clock = { SystemClock.elapsedRealtime() },
                pause = { sleep(it) },
                // The session is latched before the leave request exists, so
                // no exception from the transfer, the cleanup below, or the
                // re-enumeration can re-open the return action. The detail
                // response reads this same volatile flag.
                onLeaveDispatched = ::latchLeaveIssued,
            )
            leave.execute()
        } finally {
            claimedInterface?.let { runCatching { connection.releaseInterface(it) } }
            connection.close()
        }
        try {
            return waitForNormalMode(expected ?: pin)
        } catch (failure: Throwable) {
            // Already latched, but keep every post-submission failure in the
            // non-retryable state even if the latch was somehow missed.
            latchLeaveIssued()
            throw failure
        }
    }

    private fun waitForNormalMode(pin: Pin): Map<String, Any> {
        val deadline = SystemClock.elapsedRealtime() + RETURN_TIMEOUT_MS
        while (SystemClock.elapsedRealtime() < deadline) {
            ensureActive()
            val dfus = dfuDevices()
            if (dfus.size > 1) {
                throw DfuFailure("dfu_ambiguous", "检测到多个 STM32 ROM DFU 设备")
            }
            if (dfus.isNotEmpty()) {
                sleep(POLL_MS)
                continue
            }
            val cdcs = cdcDevices()
            if (cdcs.size > 1) {
                throw DfuFailure("ambiguous_device", "检测到多块 Crabit 手表")
            }
            if (cdcs.size == 1) {
                val device = cdcs.single()
                if (!usb.hasPermission(device)) {
                    try {
                        requestPermission(device)
                    } catch (failure: DfuFailure) {
                        throw DfuFailure(
                            "return_unverified",
                            "手表已离开 DFU，但未获得 CDC 授权，无法核对序列号和版本",
                        )
                    }
                }
                val connection = open(device)
                var claimedControl = false
                var claimedData = false
                var pipe: CdcPipe? = null
                try {
                    val serial = readSerial(device, connection)
                    if (serial != pin.serial) {
                        throw DfuFailure("identity_mismatch", "返回后的 USB 序列号与会话不一致")
                    }
                    val found = findCdcPipe(device)
                    pipe = found
                    if (!connection.claimInterface(found.control, true)) {
                        throw DfuFailure("claim_failed", "无法占用返回后的 CDC 控制接口")
                    }
                    claimedControl = true
                    if (!connection.claimInterface(found.data, true)) {
                        throw DfuFailure("claim_failed", "无法占用返回后的 CDC 数据接口")
                    }
                    claimedData = true
                    setControlLines(connection, found)
                    drain(connection, found.input)
                    val info = readInfo(connection, found, device.deviceName)
                    if (info.scheme != "a7" || info.layout != pin.layout) {
                        throw DfuFailure("layout_mismatch", "返回后的 A7 布局与会话不一致")
                    }
                    if (info.build != pin.build) {
                        throw DfuFailure("build_mismatch", "返回后的构建号与会话不一致")
                    }
                    verifyCdcUnchanged(connection, device.deviceName, pin.serial)
                    rejectPreexistingDfu()
                    synchronized(sessionLock) {
                        pinned = pin
                        phase = Phase.RETURNED
                        entryAttempted = false
                        leaveIssued = false
                    }
                    return linkedMapOf(
                        "serial" to serial,
                        "scheme" to info.scheme,
                        "layout" to info.layout.toInt(),
                        "build_id" to info.build,
                        "phase" to "returned",
                    )
                } finally {
                    pipe?.let { found ->
                        if (claimedData) runCatching { connection.releaseInterface(found.data) }
                        if (claimedControl) runCatching { connection.releaseInterface(found.control) }
                    }
                    connection.close()
                }
            }
            sleep(POLL_MS)
        }
        throw DfuFailure("return_timeout", "等待同序列号手表返回正常模式超时")
    }

    private fun observeDfuEntry(cdcName: String) {
        val deadline = SystemClock.elapsedRealtime() + ENTER_TIMEOUT_MS
        while (SystemClock.elapsedRealtime() < deadline) {
            ensureActive()
            val dfus = dfuDevices()
            if (dfus.size > 1) {
                throw DfuFailure("dfu_ambiguous", "检测到多个 STM32 ROM DFU 设备")
            }
            val cdcs = cdcDevices()
            val selected = cdcs.any { it.deviceName == cdcName }
            if (dfus.size == 1 && !selected) {
                if (cdcs.isNotEmpty()) {
                    throw DfuFailure("ambiguous_device", "切换期间出现了另一块 Crabit 手表")
                }
                return
            }
            sleep(POLL_MS)
        }
        throw DfuFailure(
            "transition_timeout",
            "未观察到同序列号 ROM DFU；固件可能拒绝或切换窗口已错过，请勿盲目重试",
        )
    }

    private fun uniqueCdc(expectedName: String?): UsbDevice {
        ensureActive()
        val watches = cdcDevices()
        if (watches.isEmpty()) {
            throw DfuFailure("device_missing", "没有检测到 Crabit 手表，请检查 OTG 连接")
        }
        if (watches.size > 1) {
            throw DfuFailure("ambiguous_device", "检测到多块 Crabit 手表，请只连接一块")
        }
        val watch = watches.single()
        if (expectedName != null && watch.deviceName != expectedName) {
            throw DfuFailure("identity_changed", "USB 设备在操作期间发生了变化")
        }
        return watch
    }

    private fun uniqueDfu(expectedName: String): UsbDevice {
        val devices = dfuDevices()
        if (devices.isEmpty()) {
            throw DfuFailure("dfu_missing", "没有检测到 STM32 ROM DFU 设备")
        }
        if (devices.size > 1) {
            throw DfuFailure("dfu_ambiguous", "检测到多个 STM32 ROM DFU 设备")
        }
        val device = devices.single()
        if (device.deviceName != expectedName) {
            throw DfuFailure("identity_changed", "ROM DFU 设备在操作期间发生了变化")
        }
        return device
    }

    private fun singleDfu(): UsbDevice {
        val devices = dfuDevices()
        if (devices.isEmpty()) {
            throw DfuFailure("dfu_missing", "没有检测到 STM32 ROM DFU 设备")
        }
        if (devices.size > 1) {
            throw DfuFailure("dfu_ambiguous", "检测到多个 STM32 ROM DFU 设备")
        }
        return devices.single()
    }

    private fun cdcDevices(): List<UsbDevice> = usb.deviceList.values.filter {
        it.vendorId == STM32_VID && it.productId == CDC_PID
    }

    private fun dfuDevices(): List<UsbDevice> = usb.deviceList.values.filter {
        it.vendorId == STM32_VID && it.productId == ROM_DFU_PID
    }

    private fun rejectPreexistingDfu() {
        if (dfuDevices().isNotEmpty()) {
            throw DfuFailure("dfu_present", "检测到预先存在的 STM32 ROM DFU；请先断开它")
        }
    }

    private fun devicePresent(name: String, vid: Int, pid: Int): Boolean =
        usb.deviceList.values.any {
            it.deviceName == name && it.vendorId == vid && it.productId == pid
        }

    private fun readSerial(device: UsbDevice, connection: UsbDeviceConnection): String {
        val serial = try {
            device.serialNumber
        } catch (_: SecurityException) {
            null
        } ?: runCatching { connection.serial }.getOrNull()
        if (serial.isNullOrBlank() || !SERIAL_PATTERN.matches(serial)) {
            throw DfuFailure("serial_unavailable", "读取不到手表的 USB 序列号")
        }
        return serial.uppercase()
    }

    private fun ensurePermission(target: UsbDevice, allowPrompt: Boolean = true) {
        if (usb.hasPermission(target)) return
        if (!allowPrompt) {
            throw DfuFailure("permission_required", "需要在手机上允许 USB/OTG 访问")
        }
        requestPermission(target)
    }

    private fun requestPermission(target: UsbDevice) {
        ensureActive()
        val waiter = ArrayBlockingQueue<Boolean>(1)
        permissionDeviceName = target.deviceName
        permissionWaiter = waiter
        try {
            registerPermissionReceiver()
            if (closed) throw DfuFailure("cancelled", "页面已关闭")
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    PendingIntent.FLAG_MUTABLE
                } else {
                    0
                }
            val intent = Intent(permissionAction).setPackage(context.packageName)
            val pending = PendingIntent.getBroadcast(context, 0, intent, flags)
            usb.requestPermission(target, pending)
            val deadline = SystemClock.elapsedRealtime() + PERMISSION_TIMEOUT_MS
            var granted: Boolean? = null
            while (granted == null) {
                ensureActive()
                val remaining = deadline - SystemClock.elapsedRealtime()
                if (remaining <= 0) break
                granted = waiter.poll(minOf(PERMISSION_POLL_MS, remaining), TimeUnit.MILLISECONDS)
                if (granted == null &&
                    !devicePresent(target.deviceName, target.vendorId, target.productId)
                ) {
                    throw DfuFailure("device_missing", "USB 设备已断开")
                }
            }
            if (granted == null) {
                throw DfuFailure("permission_timeout", "等待 USB 授权超时，请重新插线后再试")
            }
            if (!granted || !usb.hasPermission(target)) {
                throw DfuFailure("permission_denied", "未获得 USB 访问授权")
            }
        } catch (failure: DfuFailure) {
            throw failure
        } catch (error: Exception) {
            throw DfuFailure("permission_failed", error.message ?: "无法请求 USB 授权")
        } finally {
            permissionWaiter = null
            permissionDeviceName = null
            unregisterPermissionReceiver()
        }
    }

    private fun registerPermissionReceiver() {
        synchronized(receiverLock) {
            if (receiverRegistered) return
            ContextCompat.registerReceiver(
                context,
                permissionReceiver,
                IntentFilter(permissionAction),
                ContextCompat.RECEIVER_NOT_EXPORTED,
            )
            receiverRegistered = true
        }
    }

    private fun unregisterPermissionReceiver() {
        synchronized(receiverLock) {
            if (!receiverRegistered) return
            receiverRegistered = false
            runCatching { context.unregisterReceiver(permissionReceiver) }
        }
    }

    private fun open(device: UsbDevice): UsbDeviceConnection =
        usb.openDevice(device)
            ?: throw DfuFailure("open_failed", "无法打开 USB 设备")

    private fun findCdcPipe(device: UsbDevice): CdcPipe {
        val interfaces = (0 until device.interfaceCount).map { device.getInterface(it) }
        val controls = interfaces.filter {
            it.interfaceClass == UsbConstants.USB_CLASS_COMM &&
                it.interfaceSubclass == CDC_ACM_SUBCLASS
        }
        val data = interfaces.filter { it.interfaceClass == UsbConstants.USB_CLASS_CDC_DATA }
        if (controls.size != 1 || data.size != 1) {
            throw DfuFailure("interface_missing", "手表没有唯一的 CDC 控制/数据接口")
        }
        val control = controls.single()
        val dataInterface = data.single()
        val endpoints = (0 until dataInterface.endpointCount).map {
            dataInterface.getEndpoint(it)
        }
        val bulk = endpoints.filter { it.type == UsbConstants.USB_ENDPOINT_XFER_BULK }
        val input = bulk.filter { it.direction == UsbConstants.USB_DIR_IN }
        val output = bulk.filter { it.direction == UsbConstants.USB_DIR_OUT }
        if (endpoints.size != 2 || input.size != 1 || output.size != 1) {
            throw DfuFailure("interface_missing", "CDC 数据接口的端点不符合预期")
        }
        return CdcPipe(control, dataInterface, input.single(), output.single())
    }

    private fun findDfuInterface(device: UsbDevice): UsbInterface {
        val candidates = (0 until device.interfaceCount).map { device.getInterface(it) }
            .filter {
                it.interfaceClass == DFU_CLASS &&
                    it.interfaceSubclass == DFU_SUBCLASS &&
                    it.interfaceProtocol == DFU_PROTOCOL
            }
        val internal = candidates.filter { it.alternateSetting == 0 }
        if (internal.size != 1) {
            throw DfuFailure("interface_missing", "ROM DFU 没有唯一的内部 Flash 接口")
        }
        return internal.single()
    }

    private fun verifyDfuProfile(device: UsbDevice, iface: UsbInterface) {
        if (device.version != DFU_DEVICE_VERSION) {
            throw DfuFailure("dfu_profile", "ROM DFU 版本不符合固定的 STM32L432 配置")
        }
        // Android exposes the active configuration value and the alternate
        // setting; the validated Windows flow pins configuration 1 and
        // interface 0. The ROM DFU has one configuration and its control-only
        // interface carries no endpoints. Do not pin interfaceCount: Android
        // counts each DfuSe alternate setting as a separate UsbInterface.
        if (device.configurationCount != 1 || device.getConfiguration(0).id != 1) {
            throw DfuFailure("dfu_profile", "ROM DFU 配置不符合固定的 DfuSe 配置 1")
        }
        if (iface.id != 0 || iface.alternateSetting != 0 || iface.endpointCount != 0) {
            throw DfuFailure("dfu_profile", "ROM DFU 接口不是固定的内部 Flash 控制接口")
        }
        val name = iface.name
        if (name == null || !DFU_ALT_NAME.matches(name)) {
            throw DfuFailure("dfu_profile", "ROM DFU 内部 Flash 布局不符合固定的 A7 目标")
        }
    }

    private fun setControlLines(connection: UsbDeviceConnection, pipe: CdcPipe) {
        val result = connection.controlTransfer(
            DfuProtocol.BM_CLASS_OUT,
            CDC_SET_CONTROL_LINE_STATE,
            0,
            pipe.control.id,
            ByteArray(0),
            0,
            CONTROL_TIMEOUT_MS,
        )
        if (result < 0) throw DfuFailure("control_line_failed", "无法设置 CDC 控制线")
    }

    private fun proveNormalMode(
        connection: UsbDeviceConnection,
        pipe: CdcPipe,
        deviceName: String,
    ) {
        fun setBreak(value: Int) = connection.controlTransfer(
            DfuProtocol.BM_CLASS_OUT,
            CDC_SEND_BREAK,
            value,
            pipe.control.id,
            ByteArray(0),
            0,
            CONTROL_TIMEOUT_MS,
        )
        if (setBreak(0xFFFF) < 0) throw DfuFailure("break_failed", "无法发送正常模式 BREAK 探测")
        val expected = "CRABIT:BW16:CONTROL 1"
        val line: ByteArray
        val cleared: Int
        try {
            line = readLine(
                connection,
                pipe.input,
                deviceName,
                expected.toByteArray(Charsets.US_ASCII),
                SystemClock.elapsedRealtime() + PROOF_TIMEOUT_MS,
            )
        } finally {
            cleared = setBreak(0)
        }
        if (cleared < 0) throw DfuFailure("break_failed", "无法结束正常模式 BREAK 探测")
        if (lineText(line) != expected) {
            throw DfuFailure("proof_failed", "手表未回应正常模式 BREAK 探测")
        }
    }

    private fun readInfo(
        connection: UsbDeviceConnection,
        pipe: CdcPipe,
        deviceName: String,
    ): InfoReply {
        val nonce = newNonce()
        val prefix = "CRABIT:INFO $nonce ".toByteArray(Charsets.US_ASCII)
        writeFully(
            connection,
            pipe.output,
            "CRABIT:INFO $nonce\n".toByteArray(Charsets.US_ASCII),
            SystemClock.elapsedRealtime() + IO_TIMEOUT_MS,
        )
        val line = readLine(
            connection,
            pipe.input,
            deviceName,
            prefix,
            SystemClock.elapsedRealtime() + IO_TIMEOUT_MS,
        )
        val text = lineText(line)
        if (!text.startsWith(String(prefix, Charsets.US_ASCII))) {
            throw DfuFailure("bad_reply", "INFO 回复缺少 nonce")
        }
        return parseInfo(text.substring(String(prefix, Charsets.US_ASCII).length))
    }

    private fun parseInfo(payload: String): InfoReply {
        for (character in payload) {
            val value = character.code
            if (value < 0x20 || value > 0x7E) {
                throw DfuFailure("bad_reply", "INFO 回复不是 ASCII")
            }
        }
        val tokens = payload.split(' ').filter { it.isNotEmpty() }
        if (tokens.size < 2 || tokens[0] != "1") {
            throw DfuFailure("bad_reply", "INFO 协议版本不受支持")
        }
        val fields = HashMap<String, String>()
        for (token in tokens.subList(1, tokens.size)) {
            val separator = token.indexOf('=')
            if (separator <= 0 || separator == token.length - 1) continue
            fields[token.substring(0, separator)] = token.substring(separator + 1)
        }
        val scheme = fields["scheme"]
            ?: throw DfuFailure("bad_reply", "INFO 回复缺少 scheme")
        val layoutText = fields["layout"]
            ?: throw DfuFailure("bad_reply", "INFO 回复缺少 layout")
        val build = fields["build"]
            ?: throw DfuFailure("bad_reply", "INFO 回复缺少 build")
        if (!SCHEME_PATTERN.matches(scheme)) {
            throw DfuFailure("bad_reply", "INFO scheme 无效")
        }
        if (!LAYOUT_PATTERN.matches(layoutText)) {
            throw DfuFailure("bad_reply", "INFO layout 无效")
        }
        if (!BUILD_PATTERN.matches(build)) {
            throw DfuFailure("bad_reply", "INFO build 无效")
        }
        val layout = layoutText.toLongOrNull()
            ?: throw DfuFailure("bad_reply", "INFO layout 无效")
        return InfoReply(scheme, layout, build.lowercase())
    }

    private fun requireA7Layout(info: InfoReply) {
        if (info.scheme != "a7" || info.layout != A7_LAYOUT) {
            throw DfuFailure("layout_mismatch", "手表不是已确认的 A7 布局 3")
        }
    }

    private fun readProtocol(
        connection: UsbDeviceConnection,
        pipe: CdcPipe,
        deviceName: String,
    ) {
        val nonce = newNonce()
        val prefixText = "CRABIT:DFU:PROTOCOL $nonce "
        val prefix = prefixText.toByteArray(Charsets.US_ASCII)
        writeFully(
            connection,
            pipe.output,
            "CRABIT:DFU:PROTOCOL $nonce\n".toByteArray(Charsets.US_ASCII),
            SystemClock.elapsedRealtime() + IO_TIMEOUT_MS,
        )
        val line = readLine(
            connection,
            pipe.input,
            deviceName,
            prefix,
            SystemClock.elapsedRealtime() + PROOF_TIMEOUT_MS,
        )
        val text = lineText(line)
        if (!text.startsWith(prefixText)) {
            throw DfuFailure("protocol_mismatch", "DFU 协议回复缺少 nonce")
        }
        if (text.substring(prefixText.length) != A7_UPDATE_PROTOCOL.toString()) {
            throw DfuFailure("protocol_mismatch", "手表不支持已确认的 A7 更新协议")
        }
    }

    private fun readArmed(
        connection: UsbDeviceConnection,
        endpoint: UsbEndpoint,
        deviceName: String,
        nonce: String,
    ) {
        val expected = "CRABIT:DFU:ARMED $nonce"
        val line = readLine(
            connection,
            endpoint,
            deviceName,
            expected.toByteArray(Charsets.US_ASCII),
            SystemClock.elapsedRealtime() + PROOF_TIMEOUT_MS,
        )
        if (lineText(line) != expected) {
            throw DfuFailure("arm_failed", "手表未确认本次 DFU ARM")
        }
    }

    private fun stopBleForHandoff(
        connection: UsbDeviceConnection,
        pipe: CdcPipe,
        deviceName: String,
    ) {
        val deadline = SystemClock.elapsedRealtime() + BLE_STOP_TIMEOUT_MS
        var last = "none"
        while (SystemClock.elapsedRealtime() < deadline) {
            val nonce = newNonce()
            val prefixText = "CRABIT:PREFLASH:BLE $nonce "
            val prefix = prefixText.toByteArray(Charsets.US_ASCII)
            writeFully(
                connection,
                pipe.output,
                "CRABIT:PREFLASH:BLE $nonce\n".toByteArray(Charsets.US_ASCII),
                SystemClock.elapsedRealtime() + IO_TIMEOUT_MS,
            )
            val attemptDeadline = minOf(
                deadline,
                SystemClock.elapsedRealtime() + BLE_REPLY_TIMEOUT_MS,
            )
            val line = try {
                readLine(connection, pipe.input, deviceName, prefix, attemptDeadline)
            } catch (failure: DfuFailure) {
                if (failure.code == "read_timeout") {
                    last = "none"
                    sleep(BLE_RETRY_MS)
                    continue
                }
                throw failure
            }
            val text = lineText(line)
            if (!text.startsWith(prefixText)) {
                throw DfuFailure("bad_reply", "蓝牙停止回复缺少 nonce")
            }
            when (text.substring(prefixText.length)) {
                "OFF" -> return
                "REFUSED" -> throw DfuFailure(
                    "ble_refused",
                    "固件拒绝托管蓝牙停止，未发送 ARM 或 ENTER",
                )
                "BUSY" -> {
                    last = "BUSY"
                    sleep(BLE_RETRY_MS)
                }
                else -> throw DfuFailure("bad_reply", "蓝牙停止回复无效")
            }
        }
        throw DfuFailure(
            "ble_timeout",
            if (last == "BUSY") "蓝牙停止始终返回 BUSY，未发送 ARM 或 ENTER"
            else "没有收到蓝牙 OFF 确认，未发送 ARM 或 ENTER",
        )
    }

    private fun readLine(
        connection: UsbDeviceConnection,
        endpoint: UsbEndpoint,
        deviceName: String,
        prefix: ByteArray,
        deadline: Long,
    ): ByteArray {
        val buffer = ByteArray(CDC_PACKET_SIZE)
        val line = ByteArrayOutputStream()
        var overflow = false
        while (true) {
            ensureActive()
            if (!devicePresent(deviceName, STM32_VID, CDC_PID)) {
                throw DfuFailure("device_missing", "手表已断开")
            }
            val remaining = deadline - SystemClock.elapsedRealtime()
            if (remaining <= 0) {
                throw DfuFailure("read_timeout", "等待手表回复超时")
            }
            val timeout = minOf(IO_SLICE_MS.toLong(), remaining).toInt()
            val read = connection.bulkTransfer(endpoint, buffer, buffer.size, timeout)
            if (read <= 0) continue
            for (index in 0 until read) {
                val byte = buffer[index]
                if (byte == '\n'.code.toByte()) {
                    if (!overflow) {
                        line.write(byte.toInt())
                        val bytes = line.toByteArray()
                        if (bytes.hasPrefix(prefix)) return bytes
                    }
                    line.reset()
                    overflow = false
                } else if (overflow) {
                    continue
                } else if (line.size() >= MAX_LINE_BYTES) {
                    line.reset()
                    overflow = true
                } else {
                    line.write(byte.toInt())
                }
            }
        }
    }

    private fun lineText(line: ByteArray): String {
        if (line.isEmpty() || line.last() != '\n'.code.toByte()) {
            throw DfuFailure("bad_reply", "回复行未完整结束")
        }
        return String(line, 0, line.size - 1, Charsets.US_ASCII)
    }

    private fun drain(connection: UsbDeviceConnection, endpoint: UsbEndpoint) {
        val scratch = ByteArray(CDC_PACKET_SIZE)
        repeat(DRAIN_READS) {
            ensureActive()
            if (connection.bulkTransfer(endpoint, scratch, scratch.size, DRAIN_TIMEOUT_MS) <= 0) {
                return
            }
        }
    }

    private fun writeFully(
        connection: UsbDeviceConnection,
        endpoint: UsbEndpoint,
        data: ByteArray,
        deadline: Long,
    ) {
        check(endpoint.direction == UsbConstants.USB_DIR_OUT) { "CDC write requires an OUT endpoint" }
        var offset = 0
        while (offset < data.size) {
            ensureActive()
            if (SystemClock.elapsedRealtime() >= deadline) {
                val command = data.toString(Charsets.US_ASCII).substringBefore(' ')
                throw DfuFailure("write_timeout", "发送 $command 超时")
            }
            val sent = connection.bulkTransfer(
                endpoint,
                data,
                offset,
                data.size - offset,
                IO_SLICE_MS,
            )
            if (sent > 0) offset += sent
        }
    }

    private fun verifyCdcUnchanged(
        connection: UsbDeviceConnection,
        deviceName: String,
        serial: String,
    ) {
        val current = uniqueCdc(deviceName)
        if (!usb.hasPermission(current) || readSerial(current, connection) != serial) {
            throw DfuFailure("identity_changed", "USB 设备在操作期间发生了变化")
        }
    }

    /**
     * Latches "a leave may have reached the watch" for the rest of this
     * session. It is called synchronously on the worker thread immediately
     * before the leave control transfer is submitted, so the flag is already
     * true when any later failure is turned into an error reply.
     */
    private fun latchLeaveIssued() {
        synchronized(sessionLock) {
            leaveIssued = true
            if (pinned != null) phase = Phase.UNCERTAIN
            entryAttempted = false
        }
    }

    private fun setChecked(pin: Pin) {
        synchronized(sessionLock) {
            pinned = pin
            phase = Phase.CHECKED
            entryAttempted = false
            leaveIssued = false
        }
    }

    private fun requireChecked(requested: Pin): Pin {
        val current = pinned
        if (phase != Phase.CHECKED || current == null) {
            throw DfuFailure("not_checked", "请先检查并固定手表身份")
        }
        if (current != requested) {
            throw DfuFailure("identity_mismatch", "会话身份与已固定的手表不一致")
        }
        return current
    }

    private fun requireReturnable(): Pin {
        val current = pinned
        if (current == null) {
            throw DfuFailure("not_checked", "没有已固定的手表会话")
        }
        if (phase == Phase.UNCERTAIN || leaveIssued) {
            throw DfuFailure(
                "mode_uncertain",
                "已发送过正常启动交接或结果不确定；已停止再次发送，请用只读检查确认",
            )
        }
        if (phase != Phase.ENTERED && !(phase == Phase.CHECKED && entryAttempted)) {
            throw DfuFailure("not_entered", "本次会话尚未进入 ROM DFU")
        }
        return current
    }

    private fun pinFromCall(call: MethodCall): Pin {
        val serial = call.argument<String>("serial")?.uppercase()
        val layout = call.argument<Number>("layout")?.toLong()
        val build = call.argument<String>("build_id")?.lowercase()
        if (
            serial == null ||
            !SERIAL_PATTERN.matches(serial) ||
            layout == null ||
            layout != A7_LAYOUT ||
            build == null ||
            !BUILD_PATTERN.matches(build)
        ) {
            throw DfuFailure("bad_arguments", "会话身份参数无效")
        }
        return Pin(serial, layout, build)
    }

    private fun newNonce(): String {
        val bytes = ByteArray(4)
        random.nextBytes(bytes)
        val text = StringBuilder(8)
        for (byte in bytes) {
            val value = byte.toInt() and 0xFF
            text.append(HEX_DIGITS[value ushr 4]).append(HEX_DIGITS[value and 0x0F])
        }
        return text.toString()
    }

    private fun sleep(milliseconds: Long) {
        ensureActive()
        try {
            Thread.sleep(milliseconds)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            throw DfuFailure("cancelled", "页面已关闭")
        }
    }

    private fun ensureActive() {
        if (closed || Thread.currentThread().isInterrupted) {
            throw DfuFailure("cancelled", "页面已关闭")
        }
    }

    private fun ByteArray.hasPrefix(prefix: ByteArray): Boolean {
        if (size < prefix.size) return false
        for (index in prefix.indices) {
            if (this[index] != prefix[index]) return false
        }
        return true
    }

    @Suppress("DEPRECATION")
    private fun Intent.usbDeviceExtra(): UsbDevice? =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            getParcelableExtra(UsbManager.EXTRA_DEVICE, UsbDevice::class.java)
        } else {
            getParcelableExtra(UsbManager.EXTRA_DEVICE)
        }

    private data class CdcPipe(
        val control: UsbInterface,
        val data: UsbInterface,
        val input: UsbEndpoint,
        val output: UsbEndpoint,
    )

    private data class InfoReply(
        val scheme: String,
        val layout: Long,
        val build: String,
    )

    private data class Pin(
        val serial: String,
        val layout: Long,
        val build: String,
    )

    private class UsbDfuTransport(
        private val connection: UsbDeviceConnection,
    ) : DfuControlTransport {
        override fun controlTransfer(
            requestType: Int,
            request: Int,
            value: Int,
            index: Int,
            buffer: ByteArray?,
            length: Int,
            timeoutMs: Int,
        ): Int = connection.controlTransfer(
            requestType,
            request,
            value,
            index,
            buffer,
            length,
            timeoutMs,
        )
    }

    private enum class Phase { IDLE, CHECKED, ENTERED, RETURNED, UNCERTAIN }

    private companion object {
        const val CHANNEL = "crabit/workshop_usb"
        const val STM32_VID = 0x0483
        const val CDC_PID = 0x5740
        const val ROM_DFU_PID = 0xDF11
        const val DFU_CLASS = 0xFE
        const val DFU_SUBCLASS = 0x01
        const val DFU_PROTOCOL = 0x02
        const val DFU_DEVICE_VERSION = "22.00"
        const val CDC_ACM_SUBCLASS = 2
        const val CDC_SET_LINE_CODING = 0x20
        const val CDC_SET_CONTROL_LINE_STATE = 0x22
        const val CDC_SEND_BREAK = 0x23
        const val A7_LAYOUT = 3L
        const val A7_UPDATE_PROTOCOL = 1
        const val PERMISSION_TIMEOUT_MS = 60_000L
        const val PERMISSION_POLL_MS = 250L
        const val IO_TIMEOUT_MS = 5_000L
        const val PROOF_TIMEOUT_MS = 2_000L
        const val BLE_STOP_TIMEOUT_MS = 12_000L
        const val BLE_REPLY_TIMEOUT_MS = 2_000L
        const val BLE_RETRY_MS = 250L
        const val ENTER_TIMEOUT_MS = 15_000L
        const val RETURN_TIMEOUT_MS = 20_000L
        const val POLL_MS = 250L
        const val IO_SLICE_MS = 200
        const val CONTROL_TIMEOUT_MS = 1_000
        const val DRAIN_TIMEOUT_MS = 20
        const val DRAIN_READS = 4
        const val CDC_PACKET_SIZE = 64
        const val LOADER_PICK_TIMEOUT_MS = 120_000L
        const val BW16_WRITE_TIMEOUT_MS = 10_000L
        const val MAX_LINE_BYTES = 192
        const val MAX_RELEASE_ZIP_BYTES = 4 * 1024 * 1024
        val LAB_METHODS = setOf("a7LabBaseline", "a7LabCompare", "a7LabErase", "a7LabReport")
        // After any failed write only read-only calls may run. The probe is
        // included because it may ABORT a stalled control transfer.
        val MODE_METHODS = setOf(
            "enterDfu", "dfuCommandProbe", "qualifyA7Read", "returnNormal", "bw16RamPreflight",
            "writeRelease", "planRomRecovery", "writeRomRecovery", "abortRomDownload",
            "a7LabErase",
        )
        val SERIAL_PATTERN = Regex("[0-9A-Fa-f]{12}")
        val SCHEME_PATTERN = Regex("[a-z][a-z0-9-]{0,31}")
        val LAYOUT_PATTERN = Regex("[0-9]{1,10}")
        val BUILD_PATTERN = Regex("[0-9a-f]{32}|unknown")
        val SHA256_PATTERN = Regex("[0-9a-f]{64}")
        val DFU_ALT_NAME = Regex("@Internal Flash  /0x08000000/0128\\*0002Kg")
        val HEX_DIGITS = "0123456789abcdef".toCharArray()
    }
}

internal fun workshopDfuDebugBuild(flags: Int): Boolean =
    (flags and ApplicationInfo.FLAG_DEBUGGABLE) != 0
