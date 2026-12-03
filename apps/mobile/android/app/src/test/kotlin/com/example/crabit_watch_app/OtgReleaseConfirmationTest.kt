package com.example.crabit_watch_app

import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

class OtgReleaseConfirmationTest {
    private val scope = mapOf(
        "serial" to "watch-1", "layout" to 3,
        "current_build" to "old", "target_build" to "new",
        "app" to "skip", "bw16" to "write",
    )
    private val identity = mapOf("token" to "once", "tag" to "v1", "manifest_sha256" to "digest")
    private val confirmation = OtgReleaseConfirmation("once", "v1", "digest", scope)
    private val arguments = identity + scope

    @Test
    fun acceptsMatchingPublicConfirmationOnlyOnce() {
        val plans = OneShotReleasePlan<OtgReleaseConfirmation>().apply { pending = confirmation }
        assertSame(confirmation, plans.consume { it.matches(arguments, true) })
        assertNull(plans.consume { it.matches(arguments, true) })
    }

    @Test
    fun aMismatchOrReplacedStageConsumesThePublicPlan() {
        val plans = OneShotReleasePlan<OtgReleaseConfirmation>()
        for (field in arguments.keys) {
            plans.pending = confirmation
            assertNull(plans.consume { it.matches(arguments - field, true) })
            assertNull(plans.consume { it.matches(arguments, true) })
        }
        plans.pending = confirmation
        assertNull(plans.consume { it.matches(arguments, false) })
        assertNull(plans.consume { it.matches(arguments, true) })
    }

    @Test
    fun preservesTheLocalConfirmationContract() {
        val local = confirmation.copy(publicScope = null)
        val plans = OneShotReleasePlan<OtgReleaseConfirmation>().apply { pending = local }
        assertSame(local, plans.consume { it.matches(identity, true) })
    }
}
