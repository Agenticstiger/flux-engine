### Fixed

- A file clone on Linux (`clone fork`) asks the kernel with the `FICLONE` request number of the machine's architecture:
  `0x40049409` on x86, arm, s390x and riscv, and `0x80049409` on powerpc, mips, alpha and sparc, where the direction
  bits sit elsewhere. A machine whose number is not known gets a plain copy. Before, every machine was sent the first
  number. No byte of a fork changes.
