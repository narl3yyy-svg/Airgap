# Vendored: mldsa-native and mlkem-native

Constant-time ML-DSA-65 (FIPS 204) and ML-KEM-768 (FIPS 203) in portable C,
built into the Android APK as `libairgap_pq.so` (see `airgap_pq.c` and
`airgap/core/protocol/pq.py`). From the PQ Code Package (Linux Foundation),
the maintained successors to PQClean (archived in 2026). Parts of both are
formally verified (CBMC for memory safety and type safety, HOL-Light for the
assembly, which isn't used here) and both are tested for constant-time
behaviour (valgrind/ct tests upstream).

| Library | Version | Commit | License |
|---|---|---|---|
| [mldsa-native](https://github.com/pq-code-package/mldsa-native) | v2.1.0 | `c9999d77599a9f0f0281ad745ad59a83f177b22c` | Apache-2.0 OR ISC OR MIT |
| [mlkem-native](https://github.com/pq-code-package/mlkem-native) | v2.1.0 | `4d69d6b0358e678e3a694ea1bb8404a41770f68e` | Apache-2.0 OR ISC OR MIT |

Only the portable C sources are copied: `mldsa/` and `mlkem/` from each
release, without the assembly backends (`src/native/*/`, `*_asm.S`) and
everything outside those folders. Nothing is changed. Build options (in
`CMakeLists.txt` and `build.sh`): parameter sets 65 and 768, the namespaces
`agdsa_` / `agkem_`, symbols hidden except the `ag_*` wrapper functions.
Randomness: `randombytes()` in `airgap_pq.c` (the `getrandom` syscall, else
`/dev/urandom`). ML-DSA identity keys are derived from the stored 32-byte
seed (`keypair_internal`), never from `randombytes`.

To update: copy the same files from a new release, update the table and the
hashes below, and run `tests/test_pq.py`: every implementation must still
derive the same keys from the same seeds and accept each other's output.

## SHA-256 of every vendored file

```
22f7173776d0a36d3f13ec1f45d51e0502e67d17e384bddf39690d833974ff93  ./mldsa/LICENSE
4068b5075214d7a38e5c35571029c3f8b5a97b966feb7928db459807c944db3b  ./mldsa/mldsa_native.c
de1695f253c4ebfc662c05a569853e9ee0da981796fcae6503fe118855be50f1  ./mldsa/mldsa_native.h
48a9940c2a2b20f8d24179766895426101a6ce3ef334fc3736a581cc5d621c7f  ./mldsa/mldsa_native_config.h
489dd378c2931ec2218476afcfc43c90446d6b9ad685138df6392d699dfb4c11  ./mldsa/src/capability.h
1f0054f5ed70d0b2251f1c141c680fe8453f1d70e694304ba6890bf7d5205327  ./mldsa/src/cbmc.h
0cd798cbd506d8e4ccc13ce554ecbcb2fd0ef8f58cd53337bff5bfe95390c317  ./mldsa/src/common.h
f5666ecd1268e1c9dd79fb80edc1e77231014375f1332e0aa25cb06f045cce73  ./mldsa/src/context.h
5d5641f89ee92f8d33f4489b7746ca20d4226cf6ecfcc9895bf644d4bc8871e5  ./mldsa/src/ct.c
706be081c657b742247b25588b6eb75f399f73b84b33ef20179ceeb721731078  ./mldsa/src/ct.h
c115888faf009aecaca3de0b3b726a9e410bb122d87f849836e48cde6f824d0e  ./mldsa/src/debug.c
4effd0eef9b63bdf434369b69ec5d14293ad7d22031b4f5ba237c69ce2fda383  ./mldsa/src/debug.h
b8984253addafa72a0a127abbc80007509a36f23e63472d3ca54bed1d6e08d85  ./mldsa/src/fips202/fips202.c
e8eee02469e0fce1c1fef90b1ba60223875bf3492ec10368ccba687409a09180  ./mldsa/src/fips202/fips202.h
9c3f07deeee40277df068a7a6e28b57df7ea7fc9efefc400c6279f3781620f82  ./mldsa/src/fips202/fips202x4.c
dc0a3bb0664ea664147df7f4ada4354114627f0fdbbe72981216c59387071a13  ./mldsa/src/fips202/fips202x4.h
52b5134e53054d0e4dda93a48471d2d72cffc4b048f918450ac63b613e736328  ./mldsa/src/fips202/keccakf1600.c
0b8b54a10be173d712d29ac806acb73924b38b4d06c68d35b1dde06a08ed005c  ./mldsa/src/fips202/keccakf1600.h
654597e51431388591d2ec7beda892563251c2ce74458cb0ae123cd81ab1bfc8  ./mldsa/src/native/api.h
eac5f23ca899ea79736f9b30bb7e1945e88f74f89e3e78d934fc78bcf84a6bda  ./mldsa/src/native/meta.h
4c8bc6ab86d18aca4a3a7449c5888e9e61cfe73c4cece48658ab9adcb7ee73e6  ./mldsa/src/packing.c
85975730fb38c9addb54ccc2a4c20819841775882714eff77cfae6d862d01937  ./mldsa/src/packing.h
49dfc527f3690ac2d8194b0ac5f1bfe7b84883e5e5f4a8296c853146a99f74e8  ./mldsa/src/params.h
7359b764be9e4110cf03da46c9a0ee32f9db2a11aa31945cee7f5dafed74e66c  ./mldsa/src/poly.c
f7fa1acaffdc900e7890f76ff7dde6d94d049500c59795f69a9a51f9db40bda9  ./mldsa/src/poly.h
553018310128b9991cfb3762185dac345b952d2c2df474b8784a84dd1940dda0  ./mldsa/src/poly_kl.c
d1a9b1c2fcfced59a3c9c0648d9bc5836af3db51eb4527408ea6bacf4104c3ba  ./mldsa/src/poly_kl.h
76e5cdc70d90cd01f89452b271fb79e584e48c6cfa9dd508a714dfc88813cd96  ./mldsa/src/polyvec.c
0846e06b9136a556b112c67fba01fc4a54f21b408906fdc53e49144b450ea7e6  ./mldsa/src/polyvec.h
899c813ab95aad3b16d3fdbc27e4fc6f8fca96b88e0c1bc037aa383455fb47d7  ./mldsa/src/polyvec_lazy.c
6a8f115a0eff704290cfa41356af3778d2f74068d86be92b3837c6a96babc0e0  ./mldsa/src/polyvec_lazy.h
b8ccb9a34818d8e1cd0cfea9b24829ab9949cb88c20ed0648459c5c7d36aa492  ./mldsa/src/randombytes.h
f6ecb9f47d4038990b3d57e721e1f9f17fa9f3606cbb49cfa51f5620b7713008  ./mldsa/src/reduce.h
2fc8dd6f1ce513104287255e35a6087b2d17d2d8a9327eb1791e874c86f5a206  ./mldsa/src/rounding.h
c8074008df2444faf19ffb2760c61e5345a8cf29632b006738b9f1d96906c313  ./mldsa/src/sign.c
68275d4b8e0098329041db214d14112f126466c71dc7ecc4695cdd274c9b3185  ./mldsa/src/sign.h
4ed2df211b960a747e29aec04055100470def1ae8c481feb203c27fbc61a0b70  ./mldsa/src/symmetric.h
ff71471faba571ddc4fba29231b09011e351fd03d4a2131ec76bbfe9afd9e28a  ./mldsa/src/sys.h
f27b371b78b05875d22e9b98f541f265c5f9358c3ece72dc91137114556d45ee  ./mldsa/src/zetas.inc
1c730e3c2cd4f70e058519ef3e910d8bdd4ed822ae2ce689f3c63d32fc52314b  ./mlkem/LICENSE
82b19210ff7f9cf6695657df4522f7fc572e45ac170e2069b344aebf70186d8e  ./mlkem/mlkem_native.c
ca7e346422c9d85449363dcbfdd1adceedc1c40c02a2e6f73f7905ab72f1e5b9  ./mlkem/mlkem_native.h
c58ca21f293201aec00b0ebf8efe71a3e7298d3da5ac2348cc1434129d1b1a64  ./mlkem/mlkem_native_config.h
cabc222ff52aa933ccca3b5ade3c55c411ce322007a24ac4b8f91ec15eda5439  ./mlkem/src/capability.h
180bf239c5d7b84fa451727546d4fbc9595008382cfc86d4ae5791e0e5a6b910  ./mlkem/src/cbmc.h
2c3fe77c826d4f9d6f418fa8b8f87cdd9986d6add52d804e1933959f9c48a2ea  ./mlkem/src/common.h
d75f3216a6396dde694bf82027aed608720970946313b76161246dfcfb5ce013  ./mlkem/src/compress.c
fada0be5cda45ff3f973a6681dc57a626a85684f37956d857a60228cfab3b9ca  ./mlkem/src/compress.h
e6788b29f4883f57752fd8327a80dfc978eb21ad72a0055cbbaaa7b433637edf  ./mlkem/src/context.h
79425c117947834e60eb6d561a0959d71331e2ac4bdfa9dbd7604c06b0e3c629  ./mlkem/src/debug.c
d1fab329b439fc6dd9c4234f3fe053e74b000d416e0f4e4464542813667f3750  ./mlkem/src/debug.h
4a968575629b5963533ab8652ca4b3e1eba4cdfe109db23c2d7750a21df7ad6f  ./mlkem/src/fips202/fips202.c
ef3581bffe8af71ead2f330e02a33be67a09856134ca05033e5cdccdabb0e109  ./mlkem/src/fips202/fips202.h
34603da83f1bf49cdcae1539c56b9961c43f80d2d13c46e1b08e4425f370ee51  ./mlkem/src/fips202/fips202x4.c
c2ea19ba9b5826fc1169e89f323fc7893fa03bbdec6abb12158f15f986cb88eb  ./mlkem/src/fips202/fips202x4.h
28c5fc96f692635fae5a93689051695ceb37ef98fb9a90eea744fd9c04335dab  ./mlkem/src/fips202/keccakf1600.c
387c56c7b4f3a3be5fcc86d1db886c5b6de9b76b44a86b82391e179bb706a2c2  ./mlkem/src/fips202/keccakf1600.h
070dfc3b25d168229e0071bb7f3a0487cf5c54ed4841c3bf6bf38ededdc3eefa  ./mlkem/src/indcpa.c
ac6f47c959fdc97aa1882bca5f78ecfcee595ff21769f937866f2c1d1bf29109  ./mlkem/src/indcpa.h
3c803005468e55f4892b2238155b07646c5c43c5f49fb1c264255eb0f438d238  ./mlkem/src/kem.c
2a5e62dfa5832bf8bea323e23e83ed5f64bb94b7a250d6795d7ceb1c1bf8c322  ./mlkem/src/kem.h
9df7a96b91dd3bae826e0c14e003b82e6317e8b389916e003214bef3b454f4c7  ./mlkem/src/native/api.h
7b744b5383d9a44d097f6129b7512bf9d6c90c0fb8bcd04d17cc892de4828c4a  ./mlkem/src/native/meta.h
450fe3e0e50496921920473ae4321660f178c23d51f1453f3c537ee63c4158cb  ./mlkem/src/params.h
f0e0643a2c3743181b7927a9d47af0930ce7870a9d79671f64e6089fe028982e  ./mlkem/src/poly.c
86224c6d1e7ec5a4c0dcd829ae90c0cb43b4855d84dd719973d47e71b8e962d4  ./mlkem/src/poly.h
5658b2be341bc2755cb81fc984587092156c864241e2d7c26448b635ac0e1ca5  ./mlkem/src/poly_k.c
9f083dd7d3c0e34d3b3389749b2a5339809021b799f7c5c98071024de0f1a68e  ./mlkem/src/poly_k.h
137eb6e5854b8e58c2caec6eea86530c8e7495706f6f5b3e007e25a9875e164f  ./mlkem/src/randombytes.h
9263037c401d0cc4130a6f0dba76299d170b498c330f5d5c32b5ae5921bacd5f  ./mlkem/src/sampling.c
d25df90afc96a02a794dcb737236b2cb42cbd2db411ccaf274cf5ea3bf5e3c87  ./mlkem/src/sampling.h
168d0ec3bf50bd45cb0a103d7984e9ccf52f78697718b7e85efdf1beda7abc95  ./mlkem/src/symmetric.h
1e5fcbfc8e7b778ae7247f0e954ef68f8a04a3a5a93f21e2ed431d423f3b22db  ./mlkem/src/sys.h
f8f89f1b8c8e5811ce134c0d90fb7828027336afeed231dc3ccb7ee6b73b9335  ./mlkem/src/verify.c
b11810adac3ded928115f9f78b6784bdacc3827e29809631262b9a8c4d4f9d1a  ./mlkem/src/verify.h
303d1abccc4757d49a5c8df5f88080fefef617b7360056db5311bd94354096d4  ./mlkem/src/zetas.inc
```
