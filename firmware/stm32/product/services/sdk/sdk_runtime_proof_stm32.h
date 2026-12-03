#ifndef CRABIT_SDK_RUNTIME_PROOF_STM32_H
#define CRABIT_SDK_RUNTIME_PROOF_STM32_H

// STM32 platform half of the development-only SDK App runtime proof.
// Compiled only when CRABIT_SDK_VERIFY is defined by CMake.

namespace Crabit {
namespace SdkRuntimeProof {

struct MemorySample;
// Reads the NanoUI allocator on its owner task.
MemorySample sampleUiMemory(bool beginSession);

// Binds the read-only gates, the panel digest and the CDC writer.  Called once
// from the UI task before the normal UI loop starts.
void installStm32Port();

} // namespace SdkRuntimeProof
} // namespace Crabit

#endif // CRABIT_SDK_RUNTIME_PROOF_STM32_H
