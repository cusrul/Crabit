#ifndef CRABIT_SDK_ACCEPTANCE_A7_KV_PROBE_MODEL_H
#define CRABIT_SDK_ACCEPTANCE_A7_KV_PROBE_MODEL_H

#include "crabit/storage.h"

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

namespace crabit {
namespace sdk {
namespace acceptance {

// Target-independent acceptance model for the public SDK storage interface.
//
// This header deliberately knows nothing about NanoUI, Flash or the App
// adapter.  The App injects crabit::sdk::storage::load/save; host tests inject
// a fake with the same two signatures and inspect the counters and resulting
// snapshot.  No member function writes except saveNext() and tryOverQuota(),
// and both are only reachable from an explicit user button press.
//
// Payloads are exactly kQuota (256) bytes.  Pattern A and pattern B are
// deterministic, mutually exclusive byte sequences with a fixed 4-byte header.
// A loaded snapshot is "valid" only when its size is 256 and every byte matches
// one of those sequences; unrelated 256-byte data is reported as UNKNOWN, not
// silently accepted.
class KvProbeModel {
   public:
    using LoadFn = storage::Result (*)(void*, unsigned, unsigned&);
    using SaveFn = storage::Result (*)(const void*, unsigned);

    enum class Pattern : uint8_t {
        None = 0,
        A = 1,
        B = 2,
    };

    enum class LoadState : uint8_t {
        NotStarted = 0,
        Missing = 1,
        Empty = 2,
        Valid = 3,
        Recovered = 4,
        Unknown = 5,
        Failed = 6,
    };

    enum class Action : uint8_t {
        Idle = 0,
        SaveVerified = 1,      // save returned Ok and the readback matched
        SaveIoVerified = 2,    // save returned Io, readback resolved the ambiguity
        SaveMismatch = 3,      // save returned Ok but the readback did not match
        SaveError = 4,         // save returned another failure
        OverQuotaHeld = 5,     // 257-byte save returned Full and data is unchanged
        OverQuotaChanged = 6,  // 257-byte save returned Full but changed data
        OverQuotaAccepted = 7, // 257-byte save unexpectedly returned Ok
        OverQuotaIo = 8,       // 257-byte save was Full but reload failed
        OverQuotaError = 9,    // 257-byte save returned another error
    };

    static constexpr unsigned kQuota = storage::kQuota;
    static constexpr unsigned kOverQuota = kQuota + 1;

    KvProbeModel() { clearState(); }

    void bind(LoadFn load_fn, SaveFn save_fn) {
        load_fn_ = load_fn;
        save_fn_ = save_fn;
    }

    // Startup: exactly one public load and never a save.  A successful call
    // resets the counters as well, so a new App instance models an App restart.
    void start() {
        LoadFn load_fn = load_fn_;
        SaveFn save_fn = save_fn_;
        clearState();
        load_fn_ = load_fn;
        save_fn_ = save_fn;
        if (!load_fn_) {
            last_load_result_ = storage::Result::NotSupported;
            load_state_ = LoadState::Failed;
            return;
        }
        unsigned size = 0;
        last_load_result_ = callLoad(stored_, kQuota, size);
        applyLoad(last_load_result_, stored_, size);
    }

    // Explicit user action: one full 256-byte save, then one readback.  The
    // target pattern alternates A/B (A when no known pattern is stored).
    Action saveNext() {
        const Pattern target = nextPattern();
        action_pattern_ = target;
        if (!save_fn_) {
            last_save_result_ = storage::Result::NotSupported;
            last_action_ = Action::SaveError;
            return last_action_;
        }

        fillPattern(draft_, kQuota, target);
        last_save_result_ = callSave(draft_, kQuota);

        unsigned size = 0;
        const storage::Result load_result = callLoad(draft_, kQuota, size);
        last_load_result_ = load_result;
        const bool verified = load_result == storage::Result::Ok && detect(draft_, size) == target;
        applyLoad(load_result, draft_, size);

        if (verified && last_save_result_ == storage::Result::Ok) {
            last_action_ = Action::SaveVerified;
        } else if (verified && last_save_result_ == storage::Result::Io) {
            last_action_ = Action::SaveIoVerified;
        } else if (last_save_result_ == storage::Result::Ok) {
            last_action_ = Action::SaveMismatch;
        } else {
            last_action_ = Action::SaveError;
        }
        return last_action_;
    }

    // Explicit user action: one 257-byte save that the adapter must reject with
    // Full, followed by one load.  The previous snapshot is retained only when
    // that readback succeeds and is byte-identical.
    Action tryOverQuota() {
        const bool have_baseline = load_state_ == LoadState::Valid;
        action_pattern_ = pattern_;
        if (!save_fn_) {
            last_save_result_ = storage::Result::NotSupported;
            last_action_ = Action::OverQuotaError;
            return last_action_;
        }

        fillPattern(draft_, kOverQuota, nextPattern());
        last_save_result_ = callSave(draft_, kOverQuota);

        unsigned size = 0;
        const storage::Result load_result = callLoad(draft_, kQuota, size);
        last_load_result_ = load_result;
        const bool unchanged = size == stored_size_ && memcmp(stored_, draft_, size) == 0;
        applyLoad(load_result, draft_, size);

        if (last_save_result_ == storage::Result::Ok) {
            last_action_ = Action::OverQuotaAccepted;
        } else if (last_save_result_ != storage::Result::Full) {
            last_action_ = Action::OverQuotaError;
        } else if (!have_baseline ||
                   (load_result != storage::Result::Ok && load_result != storage::Result::NotFound)) {
            last_action_ = Action::OverQuotaIo;
        } else {
            last_action_ = load_result == storage::Result::Ok && unchanged
                ? Action::OverQuotaHeld : Action::OverQuotaChanged;
        }
        return last_action_;
    }

    LoadState loadState() const { return load_state_; }
    Action lastAction() const { return last_action_; }
    Pattern pattern() const { return pattern_; }
    Pattern actionPattern() const { return action_pattern_; }
    const uint8_t* snapshot() const { return stored_; }
    unsigned snapshotSize() const { return stored_size_; }
    storage::Result lastLoadResult() const { return last_load_result_; }
    storage::Result lastSaveResult() const { return last_save_result_; }
    unsigned loadCalls() const { return load_calls_; }
    unsigned saveCalls() const { return save_calls_; }

    Pattern nextPattern() const { return pattern_ == Pattern::A ? Pattern::B : Pattern::A; }

    // Testable payload helpers.  fillPattern writes size bytes; patternByte is
    // the exact expected value at an offset and is also used for verification.
    static uint8_t patternByte(Pattern pattern, unsigned index) {
        if (pattern == Pattern::None)
            return 0;
        if (index == 0)
            return pattern == Pattern::A ? 0xA1u : 0xB2u;
        if (index == 1)
            return 0x7Cu;
        if (index == 2)
            return 0x01u; // payload format version
        if (index == 3)
            return 0x00u;
        return pattern == Pattern::A ? static_cast<uint8_t>((index * 7u + 0x31u) & 0xFFu)
                                     : static_cast<uint8_t>((index * 13u + 0x5Bu) & 0xFFu);
    }

    static void fillPattern(void* data, unsigned size, Pattern pattern) {
        if (!data)
            return;
        uint8_t* out = static_cast<uint8_t*>(data);
        for (unsigned i = 0; i < size; ++i)
            out[i] = patternByte(pattern, i);
    }

    // Only an exact full-size match is recognized.  Other lengths, including
    // an empty snapshot, return None.
    static Pattern detect(const void* data, unsigned size) {
        if (!data || size != kQuota)
            return Pattern::None;
        if (matches(data, size, Pattern::A))
            return Pattern::A;
        if (matches(data, size, Pattern::B))
            return Pattern::B;
        return Pattern::None;
    }

    static uint16_t checksum(const void* data, unsigned size) {
        if (!data)
            return 0;
        const uint8_t* bytes = static_cast<const uint8_t*>(data);
        uint32_t hash = 2166136261u;
        for (unsigned i = 0; i < size; ++i) {
            hash ^= bytes[i];
            hash *= 16777619u;
        }
        return static_cast<uint16_t>(hash ^ (hash >> 16));
    }

    static const char* patternLetter(Pattern pattern) {
        switch (pattern) {
            case Pattern::A:
                return "A";
            case Pattern::B:
                return "B";
            case Pattern::None:
            default:
                return "-";
        }
    }

    static const char* resultToken(storage::Result result) {
        switch (result) {
            case storage::Result::Ok:
                return "OK";
            case storage::Result::NotSupported:
                return "NOTSUP";
            case storage::Result::NotFound:
                return "MISS";
            case storage::Result::Invalid:
                return "INVAL";
            case storage::Result::Full:
                return "FULL";
            case storage::Result::Foreign:
                return "FORGN";
            case storage::Result::Corrupt:
                return "CORRUPT";
            case storage::Result::Io:
                return "IO";
            case storage::Result::Busy:
                return "BUSY";
            case storage::Result::Recovered:
                return "RECOV";
        }
        return "?";
    }

    // Fixed-width display helpers; callers supply their own buffers.
    void formatState(char* out, size_t out_size) const {
        if (!out || out_size == 0)
            return;
        switch (load_state_) {
            case LoadState::NotStarted:
                snprintf(out, out_size, "--");
                break;
            case LoadState::Missing:
                snprintf(out, out_size, "MISSING");
                break;
            case LoadState::Empty:
                snprintf(out, out_size, "EMPTY");
                break;
            case LoadState::Valid:
                snprintf(out, out_size, "VALID %s", patternLetter(pattern_));
                break;
            case LoadState::Recovered:
                snprintf(out, out_size, "STALE %s", patternLetter(pattern_));
                break;
            case LoadState::Unknown:
                snprintf(out, out_size, "UNKNOWN");
                break;
            case LoadState::Failed:
            default:
                snprintf(out, out_size, "ERROR");
                break;
        }
    }

    void formatLoad(char* out, size_t out_size) const {
        if (!out || out_size == 0)
            return;
        switch (load_state_) {
            case LoadState::NotStarted:
                snprintf(out, out_size, "LOAD --");
                break;
            case LoadState::Missing:
                snprintf(out, out_size, "LOAD MISSING");
                break;
            case LoadState::Empty:
                snprintf(out, out_size, "LOAD EMPTY");
                break;
            case LoadState::Valid:
                snprintf(out, out_size, "LOAD VALID %s", patternLetter(pattern_));
                break;
            case LoadState::Recovered:
                snprintf(out, out_size, "LOAD STALE %s", patternLetter(pattern_));
                break;
            case LoadState::Unknown:
                snprintf(out, out_size, "LOAD UNKNOWN");
                break;
            case LoadState::Failed:
            default:
                snprintf(out, out_size, "LOAD ERR %s", resultToken(last_load_result_));
                break;
        }
    }

    void formatData(char* out, size_t out_size) const {
        if (!out || out_size == 0)
            return;
        if (load_state_ == LoadState::NotStarted || load_state_ == LoadState::Failed) {
            snprintf(out, out_size, "SZ --");
        } else if (load_state_ == LoadState::Missing) {
            snprintf(out, out_size, "SZ 0 NO DATA");
        } else if (load_state_ == LoadState::Empty) {
            snprintf(out, out_size, "SZ 0 EMPTY");
        } else {
            snprintf(out, out_size, "SZ %u %s SUM %04X", stored_size_,
                     patternLetter(pattern_), static_cast<unsigned>(checksum(stored_, stored_size_)));
        }
    }

    void formatSaveLabel(char* out, size_t out_size) const {
        if (!out || out_size == 0)
            return;
        snprintf(out, out_size, "SAVE %s", patternLetter(nextPattern()));
    }

    void formatAction(char* out, size_t out_size) const {
        if (!out || out_size == 0)
            return;
        switch (last_action_) {
            case Action::Idle:
                snprintf(out, out_size, "IDLE - NO WRITE");
                break;
            case Action::SaveVerified:
                snprintf(out, out_size, "SAVED %s OK", patternLetter(action_pattern_));
                break;
            case Action::SaveIoVerified:
                snprintf(out, out_size, "SAVE IO RB %s", patternLetter(action_pattern_));
                break;
            case Action::SaveMismatch:
                snprintf(out, out_size, "SAVE %s NO RB", patternLetter(action_pattern_));
                break;
            case Action::SaveError:
                snprintf(out, out_size, "SAVE ERR %s", resultToken(last_save_result_));
                break;
            case Action::OverQuotaHeld:
                snprintf(out, out_size, "257 FULL KEPT %s", patternLetter(action_pattern_));
                break;
            case Action::OverQuotaChanged:
                snprintf(out, out_size, "257 FULL CHANGED");
                break;
            case Action::OverQuotaAccepted:
                snprintf(out, out_size, "257 ACCEPTED");
                break;
            case Action::OverQuotaError:
                snprintf(out, out_size, "257 ERR %s", resultToken(last_save_result_));
                break;
            case Action::OverQuotaIo:
            default:
                snprintf(out, out_size, "257 FULL NO RB");
                break;
        }
    }

   private:
    void clearState() {
        memset(stored_, 0, sizeof(stored_));
        memset(draft_, 0, sizeof(draft_));
        stored_size_ = 0;
        pattern_ = Pattern::None;
        action_pattern_ = Pattern::None;
        load_state_ = LoadState::NotStarted;
        last_action_ = Action::Idle;
        last_load_result_ = storage::Result::NotSupported;
        last_save_result_ = storage::Result::NotSupported;
        load_calls_ = 0;
        save_calls_ = 0;
    }

    storage::Result callLoad(void* data, unsigned capacity, unsigned& size) {
        ++load_calls_;
        size = 0;
        const auto result = load_fn_ ? load_fn_(data, capacity, size) : storage::Result::NotSupported;
        if (result != storage::Result::Ok && result != storage::Result::Recovered)
            size = 0;
        if (size > capacity) {
            size = 0;
            return storage::Result::Invalid;
        }
        return result;
    }

    storage::Result callSave(const void* data, unsigned size) {
        ++save_calls_;
        return save_fn_ ? save_fn_(data, size) : storage::Result::NotSupported;
    }

    void applyLoad(storage::Result result, const uint8_t* data, unsigned size) {
        if (result == storage::Result::Ok || result == storage::Result::Recovered) {
            if (data != stored_)
                memcpy(stored_, data, size);
            stored_size_ = size;
            pattern_ = detect(stored_, stored_size_);
            if (result == storage::Result::Recovered) {
                load_state_ = LoadState::Recovered;
            } else if (stored_size_ == 0) {
                load_state_ = LoadState::Empty;
            } else if (pattern_ == Pattern::None) {
                load_state_ = LoadState::Unknown;
            } else {
                load_state_ = LoadState::Valid;
            }
        } else if (result == storage::Result::NotFound) {
            stored_size_ = 0;
            pattern_ = Pattern::None;
            load_state_ = LoadState::Missing;
        } else {
            // The contract leaves size unchanged on failure, so do not trust
            // the destination buffer or retain it as a visible value.
            stored_size_ = 0;
            pattern_ = Pattern::None;
            load_state_ = LoadState::Failed;
        }
    }

    static bool matches(const void* data, unsigned size, Pattern pattern) {
        const uint8_t* bytes = static_cast<const uint8_t*>(data);
        for (unsigned i = 0; i < size; ++i) {
            if (bytes[i] != patternByte(pattern, i))
                return false;
        }
        return true;
    }

    LoadFn load_fn_ = nullptr;
    SaveFn save_fn_ = nullptr;

    uint8_t stored_[kQuota] = {};
    uint8_t draft_[kOverQuota] = {};
    unsigned stored_size_ = 0;

    Pattern pattern_ = Pattern::None;
    Pattern action_pattern_ = Pattern::None;
    LoadState load_state_ = LoadState::NotStarted;
    Action last_action_ = Action::Idle;
    storage::Result last_load_result_ = storage::Result::NotSupported;
    storage::Result last_save_result_ = storage::Result::NotSupported;
    unsigned load_calls_ = 0;
    unsigned save_calls_ = 0;
};

} // namespace acceptance
} // namespace sdk
} // namespace crabit

#endif // CRABIT_SDK_ACCEPTANCE_A7_KV_PROBE_MODEL_H
