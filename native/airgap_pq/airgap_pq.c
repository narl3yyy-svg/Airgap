/*
 * libairgap_pq: constant-time ML-DSA-65 (FIPS 204) and ML-KEM-768 (FIPS 203)
 * for builds whose `cryptography` is too old to have them (Android).
 *
 * A thin C API over mldsa-native and mlkem-native (vendor/, see VENDOR.md),
 * called from airgap/core/protocol/pq.py with ctypes. Only the ag_* functions
 * below are exported; the libraries' own symbols stay hidden.
 *
 * Every function returns 0 on success and non-zero on failure.
 */

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "mldsa_native.h"
#include "mlkem_native.h"

#if defined(__APPLE__)
#include <stdlib.h> /* arc4random_buf */
#elif defined(__linux__) || defined(__ANDROID__)
#include <errno.h>
#include <fcntl.h>
#include <sys/syscall.h>
#include <unistd.h>
#endif

#define AG_EXPORT __attribute__((visibility("default")))

/* The libraries' only source of randomness: the hedge in ML-DSA signing, and
 * ML-KEM key generation and encapsulation. ML-DSA identity keys never come
 * through here: they're derived from the stored 32-byte seed. */
int randombytes(uint8_t *out, size_t outlen);
int randombytes(uint8_t *out, size_t outlen)
{
#if defined(__APPLE__)
  arc4random_buf(out, outlen);
  return 0;
#elif defined(__linux__) || defined(__ANDROID__)
  size_t done = 0;
#if defined(SYS_getrandom)
  /* The syscall, not the libc wrapper: Android's libc has it from API 28 only,
   * the kernel (3.17+) on every phone this app runs on. */
  while (done < outlen)
  {
    long n = syscall(SYS_getrandom, out + done, outlen - done, 0);
    if (n < 0)
    {
      if (errno == EINTR)
      {
        continue;
      }
      break; /* ENOSYS: fall back to /dev/urandom */
    }
    done += (size_t)n;
  }
  if (done == outlen)
  {
    return 0;
  }
#endif
  {
    int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (fd < 0)
    {
      return -1;
    }
    while (done < outlen)
    {
      ssize_t n = read(fd, out + done, outlen - done);
      if (n < 0 && errno == EINTR)
      {
        continue;
      }
      if (n <= 0)
      {
        close(fd);
        return -1;
      }
      done += (size_t)n;
    }
    close(fd);
    return 0;
  }
#else
#error "no randomness source for this platform"
#endif
}

/* ── ML-DSA-65 ── */

AG_EXPORT int ag_mldsa65_keypair_from_seed(const uint8_t seed[32], uint8_t *pk,
                                           uint8_t *sk)
{
  return agdsa_keypair_internal(pk, sk, seed);
}

AG_EXPORT int ag_mldsa65_sign(uint8_t *sig, const uint8_t *m, size_t mlen,
                              const uint8_t *ctx, size_t ctxlen,
                              const uint8_t *sk)
{
  /* Hedged signing (fresh randomness mixed in), as FIPS 204 recommends. */
  return agdsa_signature(sig, m, mlen, ctx, ctxlen, sk);
}

AG_EXPORT int ag_mldsa65_verify(const uint8_t *sig, const uint8_t *m,
                                size_t mlen, const uint8_t *ctx, size_t ctxlen,
                                const uint8_t *pk)
{
  return agdsa_verify(sig, m, mlen, ctx, ctxlen, pk);
}

/* ── ML-KEM-768 ── */

AG_EXPORT int ag_mlkem768_keypair(uint8_t *pk, uint8_t *sk)
{
  return agkem_keypair(pk, sk);
}

AG_EXPORT int ag_mlkem768_enc(uint8_t *ct, uint8_t *ss, const uint8_t *pk)
{
  /* Includes the FIPS 203 encapsulation-key check: a malformed key fails. */
  return agkem_enc(ct, ss, pk);
}

AG_EXPORT int ag_mlkem768_dec(uint8_t *ss, const uint8_t *ct, const uint8_t *sk)
{
  return agkem_dec(ss, ct, sk);
}

/* For the log and Settings. */
AG_EXPORT const char *ag_version(void)
{
  return "mldsa-native 2.1.0, mlkem-native 2.1.0";
}
