package com.example.crabit_watch_app

internal class OneShotReleasePlan<T : Any> {
    var pending: T? = null

    fun consume(matches: (T) -> Boolean): T? {
        val plan = pending
        pending = null
        return plan?.takeIf(matches)
    }
}

internal data class OtgReleaseConfirmation(
    val token: String,
    val tag: String,
    val manifestSha256: String,
    val publicScope: Map<String, Any>? = null,
) {
    fun matches(arguments: Map<*, *>?, stagedReleaseMatches: Boolean): Boolean =
        token.isNotEmpty() && arguments != null &&
            arguments["token"] == token && arguments["tag"] == tag &&
            arguments["manifest_sha256"] == manifestSha256 &&
            (publicScope == null ||
                (stagedReleaseMatches && publicScope.all { (key, value) -> arguments[key] == value }))
}
