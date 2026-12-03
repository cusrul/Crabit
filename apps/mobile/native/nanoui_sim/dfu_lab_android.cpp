#include <cerrno>
#include <jni.h>
#include <linux/usbdevice_fs.h>
#include <sys/ioctl.h>

// One GETSTATUS on the already claimed Java connection. This cannot emit an OUT
// request, change interface, open a device, or retry a failed transfer.
extern "C" JNIEXPORT jint JNICALL
Java_com_example_crabit_1watch_1app_A7LabNative_getStatus(
    JNIEnv* env, jobject, jint fd, jbyteArray data, jint timeout) {
    if (fd < 0 || !data || env->GetArrayLength(data) != 6 ||
        timeout < 1 || timeout > 5000) {
        return -EINVAL;
    }
    unsigned char status[6]{};
    usbdevfs_ctrltransfer transfer{};
    transfer.bRequestType = 0xA1;
    transfer.bRequest = 0x03;
    transfer.wLength = sizeof(status);
    transfer.timeout = timeout;
    transfer.data = status;
    int result = ioctl(fd, USBDEVFS_CONTROL, &transfer);
    if (result < 0) return -errno;
    if (result == static_cast<int>(sizeof(status))) {
        env->SetByteArrayRegion(data, 0, result, reinterpret_cast<jbyte*>(status));
    }
    return result;
}
