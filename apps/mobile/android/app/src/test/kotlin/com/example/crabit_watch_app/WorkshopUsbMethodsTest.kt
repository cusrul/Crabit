package com.example.crabit_watch_app

import com.example.crabit_watch_app.WorkshopUsbMethods.Access
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class WorkshopUsbMethodsTest {
    private val releaseSurface = setOf(
        "probe",
        "probeSilent",
        "stageRelease",
            "stageReleaseBytes",
            "stagePublicRelease",
        "pickBw16Loader",
        "planRelease",
        "writeRelease",
    )

    private val debugOnlySurface = setOf(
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

    @Test
    fun `release exposes only the product write path`() {
        assertEquals(releaseSurface, WorkshopUsbMethods.RELEASE)
        for (method in releaseSurface) {
            assertEquals(method, Access.ALLOWED, WorkshopUsbMethods.access(method, false))
        }
    }

    @Test
    fun `release rejects every diagnostic and direct ROM or erase method`() {
        assertEquals(debugOnlySurface, WorkshopUsbMethods.DEBUG_ONLY)
        assertTrue(WorkshopUsbMethods.RELEASE.intersect(WorkshopUsbMethods.DEBUG_ONLY).isEmpty())
        for (method in debugOnlySurface) {
            assertEquals(method, Access.DEBUG_ONLY, WorkshopUsbMethods.access(method, false))
        }
    }

    @Test
    fun `debug keeps every diagnostic but cannot extend the known surface`() {
        assertEquals(releaseSurface + debugOnlySurface, WorkshopUsbMethods.DEBUG)
        for (method in WorkshopUsbMethods.DEBUG) {
            assertEquals(method, Access.ALLOWED, WorkshopUsbMethods.access(method, true))
        }
        for (method in listOf("", "probe ", "PROBE", "stageRelease\n", "write", "recover")) {
            assertEquals(method, Access.NOT_IMPLEMENTED, WorkshopUsbMethods.access(method, true))
            assertEquals(method, Access.NOT_IMPLEMENTED, WorkshopUsbMethods.access(method, false))
        }
    }

    @Test
    fun `a release build cannot reach a debug-only method even by case or suffix`() {
        for (method in debugOnlySurface) {
            assertEquals(method, Access.DEBUG_ONLY, WorkshopUsbMethods.access(method, false))
            for (variant in listOf(method.uppercase(), "$method ", "$method\n")) {
                assertEquals(
                    variant,
                    Access.NOT_IMPLEMENTED,
                    WorkshopUsbMethods.access(variant, false),
                )
            }
        }
    }
}
