package com.example.crabit_watch_app

import java.security.AlgorithmParameters
import java.security.GeneralSecurityException
import java.security.KeyFactory
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec
import java.security.spec.ECParameterSpec
import java.security.spec.X509EncodedKeySpec

internal object PublicManifestSignature {
    fun verify(manifest: ByteArray, signature: ByteArray, trustedKey: ByteArray): Boolean {
        if (manifest.size !in 1..65536 || signature.size !in 8..72 || trustedKey.size !in 1..256) {
            return false
        }
        return try {
            val key = KeyFactory.getInstance("EC")
                .generatePublic(X509EncodedKeySpec(trustedKey)) as? ECPublicKey ?: return false
            val p256 = AlgorithmParameters.getInstance("EC").run {
                init(ECGenParameterSpec("secp256r1"))
                getParameterSpec(ECParameterSpec::class.java)
            }
            val actual = key.params
            if (actual.curve != p256.curve || actual.generator != p256.generator ||
                actual.order != p256.order || actual.cofactor != p256.cofactor
            ) return false
            Signature.getInstance("SHA256withECDSA").run {
                initVerify(key)
                update(manifest)
                verify(signature)
            }
        } catch (_: GeneralSecurityException) {
            false
        }
    }
}
