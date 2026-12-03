package com.example.crabit_watch_app

/**
 * Explicit crabit/workshop_usb method surface for each build variant.
 *
 * Release carries the product write path only: read-only probe, validated ZIP
 * staging, the pinned RAM loader picker, planning and the two-chip write.
 * Manual mode changes, direct ROM recovery, erase experiments and diagnostic
 * trace stay debug-only, and unknown names are never enabled by either build.
 */
internal object WorkshopUsbMethods {
    val RELEASE: Set<String> = linkedSetOf(
        "probe",
        "probeSilent",
        "stageRelease",
        "stageReleaseBytes",
        "stagePublicRelease",
        "pickBw16Loader",
        "planRelease",
        "writeRelease",
    )

    val DEBUG_ONLY: Set<String> = linkedSetOf(
        "dfuCommandProbe",
        "enterDfu",
        "qualifyA7Read",
        "returnNormal",
        "bw16RamPreflight",
        "planRomRecovery",
        "writeRomRecovery",
        "abortRomDownload",
        "a7LabBaseline",
        "a7LabCompare",
        "a7LabErase",
        "a7LabReport",
    )

    val DEBUG: Set<String> = RELEASE + DEBUG_ONLY

    fun access(method: String, debugBuild: Boolean): Access {
        if (method in RELEASE) return Access.ALLOWED
        if (method in DEBUG_ONLY) {
            return if (debugBuild) Access.ALLOWED else Access.DEBUG_ONLY
        }
        return Access.NOT_IMPLEMENTED
    }

    enum class Access { ALLOWED, DEBUG_ONLY, NOT_IMPLEMENTED }
}
