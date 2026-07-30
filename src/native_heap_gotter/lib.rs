// Copyright 2025-Present Datadog, Inc. https://www.datadoghq.com/
// SPDX-License-Identifier: Apache-2.0

//! C FFI bindings for [`libdd_profiling_heap_gotter`]. Mirrors upstream
//! `libdatadog/libdd-profiling-heap-gotter-ffi/src/lib.rs` (v37.0.0).
//!
//! Also exposes `ddtrace_heap_gotter_live_heap_enabled`, which reports whether
//! this artifact was built with live-heap tracking (Phase 2: `ddheap:free` +
//! retain flagging).

#![cfg_attr(not(test), deny(clippy::panic))]
#![cfg_attr(not(test), deny(clippy::unwrap_used))]
#![cfg_attr(not(test), deny(clippy::expect_used))]
#![cfg_attr(not(test), deny(clippy::todo))]
#![cfg_attr(not(test), deny(clippy::unimplemented))]
#![cfg_attr(not(test), deny(clippy::unreachable))]

use function_name::named;
use libdd_common_ffi::{wrap_with_void_ffi_result, VoidResult};

/// Install GOT overrides for supported heap-allocation symbols in the current process.
///
/// Installation is permanent: there is no un-install (see [`libdd_profiling_heap_gotter`]
/// for why). GOT entries are patched to point at functions in this library, so
/// the library containing these hooks must remain loaded for the life of the
/// process; unloading it would leave dangling function pointers.
///
/// On non-Linux targets this returns an error indicating that nothing
/// could be installed; the rest of the API can still be called safely.
#[no_mangle]
#[must_use]
#[named]
pub extern "C" fn ddog_heap_gotter_install() -> VoidResult {
    wrap_with_void_ffi_result!({
        let installed = libdd_profiling_heap_gotter::install_heap_overrides();
        anyhow::ensure!(installed, "no heap GOT overrides could be installed");
    })
}

/// Re-scan loaded libraries and patch newly-introduced GOT entries.
///
/// This is normally called automatically by the installed `dlopen` hook, but language runtimes may
/// call it explicitly after unusual native-extension loading flows. No-op on non-Linux targets.
#[no_mangle]
#[must_use]
#[named]
pub extern "C" fn ddog_heap_gotter_update() -> VoidResult {
    wrap_with_void_ffi_result!({
        libdd_profiling_heap_gotter::update_heap_overrides();
    })
}

/// Return whether heap GOT overrides are currently installed in this process. Always `false` on
/// non-Linux targets.
#[no_mangle]
#[must_use]
pub extern "C" fn ddog_heap_gotter_is_installed() -> bool {
    libdd_profiling_heap_gotter::heap_overrides_are_installed()
}

/// Report whether this cdylib was built with live-heap tracking (Phase 2:
/// the `ddheap:free` USDT + per-allocation retain flagging), so the free side
/// can be reconciled against allocations. This is a *compile-time* property of
/// the shipped artifact — alloc-only builds return `false`, live-heap builds
/// return `true` — and is NOT a runtime toggle. The Python activator surfaces
/// it so the profiler can report which native-heap mode is armed.
///
/// AIDEV-NOTE: `cfg!(feature = "live-heap")` here is our crate's own feature,
/// declared in Cargo.toml as a pure forward to
/// `libdd-profiling-heap-gotter/live-heap`. It is true iff the artifact was
/// built with `--features live-heap`, which is exactly the condition under
/// which the sampler compiled in DD_HEAP_LIVE_TRACKING and emits `ddheap:free`.
/// Keep this boolean in lockstep with the Cargo feature so the runtime signal
/// never disagrees with the ELF `.note.stapsdt` reality.
#[no_mangle]
pub extern "C" fn ddtrace_heap_gotter_live_heap_enabled() -> bool {
    cfg!(feature = "live-heap")
}

/// Test-only: number of times a patched hook (`malloc`/`free`) has run in
/// this process. Lets integration tests prove the patched GOT was actually
/// exercised, not just that nothing crashed. Not part of the production API
/// surface; only compiled in with the `test-support` feature.
#[cfg(feature = "test-support")]
#[no_mangle]
#[must_use]
pub extern "C" fn ddog_heap_gotter_test_hook_hits() -> u64 {
    libdd_profiling_heap_gotter::test_hook_hits()
}

/// Test-only: allocate via ``malloc`` through this cdylib's PLT/GOT entry.
///
/// ``ctypes.CDLL(None).malloc`` resolves the libc symbol with ``dlsym`` and
/// bypasses patched GOT slots, so it cannot prove the interposer ran. Calling
/// ``malloc`` from inside the gotter cdylib exercises the same relocation the
/// production hooks patch.
#[cfg(feature = "test-support")]
#[no_mangle]
pub extern "C" fn ddtrace_heap_gotter_test_malloc_probe(size: usize) -> *mut std::ffi::c_void {
    // SAFETY: libc malloc ABI; forwarded through this object's PLT after install.
    unsafe { libc::malloc(size) }
}

/// Test-only: free a pointer allocated by [`ddtrace_heap_gotter_test_malloc_probe`].
#[cfg(feature = "test-support")]
#[no_mangle]
pub extern "C" fn ddtrace_heap_gotter_test_free_probe(ptr: *mut std::ffi::c_void) {
    // SAFETY: libc free ABI; forwarded through this object's PLT after install.
    unsafe { libc::free(ptr) }
}
