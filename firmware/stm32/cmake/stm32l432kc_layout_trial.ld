/* Offline-only STM32L432KCU6 split-Flash candidate.
 * Startup and RAM layout follow ../STM32L432KBUx_FLASH.ld; its ST license
 * and attribution apply to the inherited layout.
 */
ENTRY(Reset_Handler)

MEMORY
{
  RAM (xrw)        : ORIGIN = 0x20000000, LENGTH = 64K
  RAM2 (xrw)       : ORIGIN = 0x10000000, LENGTH = 16K
  FLASH_LOW (rx)   : ORIGIN = 0x08000000, LENGTH = 112K
  /* Pages 56–62 are reserved. Page 127 is reserved for system settings. */
  FLASH_HIGH (rx)  : ORIGIN = 0x0801F800, LENGTH = 128K
}

/* Historical runtime placement, only for reproducing the offline trial. */
__crabit_store_start = 0x0801C000;
__crabit_store_end = ORIGIN(FLASH_HIGH);
__crabit_store_index = __crabit_store_end - 2K;

_estack = ORIGIN(RAM) + LENGTH(RAM);
_Min_Heap_Size = 0x200;
_Min_Stack_Size = 0x400;

/* Separate PT_LOADs so that even inter-section padding cannot cover the hole. */
PHDRS
{
  low PT_LOAD FLAGS(5);
  high PT_LOAD FLAGS(5);
  ram PT_LOAD FLAGS(6);
  ram_zero PT_LOAD FLAGS(6);
}

SECTIONS
{
  .isr_vector :
  {
    . = ALIGN(8);
    KEEP(*(.isr_vector))
    . = ALIGN(8);
  } >FLASH_LOW :low

  /* Place startup and .text._Z* C++ function sections in the low region.
     The high region gets all remaining code and constants. No LTO temp-file
     names or per-build object order are used as placement rules. */
  .text.low :
  {
    *(.text.Reset_Handler .text.Default_Handler)
    *(.text._Z*)
    . = ALIGN(8);
  } >FLASH_LOW :low

  .text :
  {
    *(.text .text*)
    *(.glue_7 .glue_7t .eh_frame)
    KEEP(*(.init))
    KEEP(*(.fini))
    . = ALIGN(8);
    _etext = .;
  } >FLASH_HIGH :high

  .rodata : { *(.rodata .rodata*) . = ALIGN(8); } >FLASH_HIGH :high
  .ARM.extab : { *(.ARM.extab* .gnu.linkonce.armextab.*) . = ALIGN(8); } >FLASH_HIGH :high
  .ARM :
  {
    __exidx_start = .;
    *(.ARM.exidx*)
    __exidx_end = .;
    . = ALIGN(8);
  } >FLASH_HIGH :high

  .preinit_array :
  {
    PROVIDE_HIDDEN(__preinit_array_start = .);
    KEEP(*(.preinit_array*))
    PROVIDE_HIDDEN(__preinit_array_end = .);
    . = ALIGN(8);
  } >FLASH_HIGH :high
  .init_array :
  {
    PROVIDE_HIDDEN(__init_array_start = .);
    KEEP(*(SORT(.init_array.*)))
    KEEP(*(.init_array*))
    PROVIDE_HIDDEN(__init_array_end = .);
    . = ALIGN(8);
  } >FLASH_HIGH :high
  .fini_array :
  {
    PROVIDE_HIDDEN(__fini_array_start = .);
    KEEP(*(SORT(.fini_array.*)))
    KEEP(*(.fini_array*))
    PROVIDE_HIDDEN(__fini_array_end = .);
    . = ALIGN(8);
  } >FLASH_HIGH :high

  /* Keep each file-backed PT_LOAD on its own erase pages. The padding is
     outside the constructor/destructor arrays and inside FLASH_HIGH. */
  .flash_page_pad : { . = ALIGN(0x800); } >FLASH_HIGH :high

  _sidata = LOADADDR(.data);
  .data :
  {
    . = ALIGN(8);
    _sdata = .;
    *(.data .data*)
    . = ALIGN(8);
    _edata = .;
  } >RAM AT>FLASH_HIGH :ram

  .bss (NOLOAD) : AT(ADDR(.bss))
  {
    . = ALIGN(4);
    _sbss = .;
    __bss_start__ = .;
    *(.bss .bss*)
    *(COMMON)
    . = ALIGN(4);
    _ebss = .;
    __bss_end__ = .;
  } >RAM :ram_zero

  ._user_heap_stack (NOLOAD) : AT(ADDR(._user_heap_stack))
  {
    . = ALIGN(8);
    PROVIDE(end = .);
    PROVIDE(_end = .);
    . += _Min_Heap_Size + _Min_Stack_Size;
    . = ALIGN(8);
  } >RAM :ram_zero

  /DISCARD/ : { libc.a(*) libm.a(*) libgcc.a(*) }
  .ARM.attributes 0 : { *(.ARM.attributes) } :NONE
}

ASSERT(ADDR(.isr_vector) == ORIGIN(FLASH_LOW), "Vector table moved from STM32 Flash base")
ASSERT((_sidata & 0x7ff) == 0, "RAM initializers share a Flash erase page")
