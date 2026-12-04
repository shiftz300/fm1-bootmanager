# Reproducing the SLOOP 3.4.4 adapter

The importer accepts the original plaintext area from [SLOOP v3.4.4-beta](https://github.com/isod89/sloop3-fm1/releases/tag/v3.4.4-beta). The adapter moves the XIP program to logical address 0x02010000 and groups code ahead of read-only tables so short branches stay within reach. The RAM program is relinked against it. Both the entry ABI and the sample bank at physical offset 0x49400 are preserved.

To reproduce the binary delta, start in a clean checkout of that upstream tag. Set `TC` to the bin directory of pi32v2 LLVM 23.1.5-2 and `MANAGER` to this repository. Use the C locale so the linker receives objects in the same order.

```sh
export LC_ALL=C
INSTALLER_E2E=0 EDITOR_E2E=0 sh fw/build.sh "$TC"
work=$(mktemp -d)
git -C "$work" init -q
cat build/fw/ram.bin build/fw/xcode.bin > "$work/code.bin"
git -C "$work" add code.bin
git apply "$MANAGER/patches/sloop3-344-shared-linker.patch"
"$TC/ld.lld" -T fw/ram.ld --gc-sections -o "$work/shared.elf" build/fw/o/*.o \
  "$TC/../lib/clang/23/lib/pi32v2/libclang_rt.builtins.a"
"$TC/llvm-objcopy" -O binary -j .entry -j .text -j .data "$work/shared.elf" "$work/ram.bin"
"$TC/llvm-objcopy" -O binary -j .xtext "$work/shared.elf" "$work/xip.bin"
cat "$work/ram.bin" "$work/xip.bin" > "$work/code.bin"
git -C "$work" diff --binary -- code.bin > "$work/adapter.patch"
cmp "$work/adapter.patch" "$MANAGER/patches/sloop3-344-shared.patch"
```

The SHA-256 of the relocated concatenation is `819a133b0fc13be0bc8578b7a12c6738ab35fc60100ec011b40252d526cc83b0`. The importer checks this and the original release digest before packaging. Future upstream releases need their own verified adaptation.
