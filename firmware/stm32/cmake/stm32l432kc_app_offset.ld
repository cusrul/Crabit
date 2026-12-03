/*
 * Offline-only STM32L432KCU6 application-partition linker script.
 *
 * This is NOT the stock layout and NOT a drop-in flashable image. It links the
 * ordinary application against the proposed single-USB recovery partition:
 *
 *   boot/resident  [0x08000000, 0x08004000)  16 KiB, excluded from this ELF
 *   commit record  [0x08004000, 0x08004800)   2 KiB, excluded from this ELF
 *   application    [0x08004800, 0x0803C000) 222 KiB, linked here
 *   Store          [0x0803C000, 0x0803F800)  14 KiB, unchanged, excluded
 *   Settings       [0x0803F800, 0x08040000)   2 KiB, unchanged, excluded
 *
 * The runtime still expects the resident stage (or a debugger) to enter this
 * image at its own reset vector. The ELF proves partition bounds, vector
 * placement and vector-table base only; it does not prove that the current
 * board can currently boot it.
 *
 * Startup and RAM layout follow ../STM32L432KBUx_FLASH.ld; its ST license
 * and attribution apply to the inherited layout.
 */
ENTRY(Reset_Handler)

MEMORY
{
  RAM (xrw)        : ORIGIN = 0x20000000, LENGTH = 64K
  RAM2 (xrw)       : ORIGIN = 0x10000000, LENGTH = 16K
  BOOT (r)         : ORIGIN = 0x08000000, LENGTH = 16K
  COMMIT (r)       : ORIGIN = 0x08004000, LENGTH = 2K
  APP (rx)         : ORIGIN = 0x08004800, LENGTH = 222K
  STORE (r)        : ORIGIN = 0x0803C000, LENGTH = 14K
  SETTINGS (r)     : ORIGIN = 0x0803F800, LENGTH = 2K
}

__crabit_store_start = ORIGIN(STORE);
__crabit_store_end = ORIGIN(STORE) + LENGTH(STORE);
__crabit_store_index = __crabit_store_end - 2K;

_estack = ORIGIN(RAM) + LENGTH(RAM);    /* end of RAM */
_Min_Heap_Size = 0x200;      /* required amount of heap  */
_Min_Stack_Size = 0x400;     /* required amount of stack */

ASSERT(ORIGIN(BOOT) == 0x08000000 && ORIGIN(BOOT) + LENGTH(BOOT) == ORIGIN(COMMIT),
       "Resident and commit partitions must be contiguous from Flash base")
ASSERT(ORIGIN(COMMIT) + LENGTH(COMMIT) == ORIGIN(APP),
       "Application partition must start after the commit record")
ASSERT(ORIGIN(APP) + LENGTH(APP) == __crabit_store_start,
       "Application partition must end where the existing Store begins")
ASSERT(__crabit_store_end == ORIGIN(SETTINGS) &&
       ORIGIN(SETTINGS) + LENGTH(SETTINGS) == 0x08040000,
       "STM32 Flash partitions must be contiguous and cover 256 KiB")

SECTIONS
{
  /* Metadata for the offline ELF checker, not a programmed Flash section.
     The descriptor is unchanged so the host still reports the tail Store. */
  .crabit_layout 0 (INFO) :
  {
    LONG(1)
    LONG(__crabit_store_start)
    LONG(__crabit_store_end)
  }

  /* The startup code goes first into the application partition */
  .isr_vector :
  {
    . = ALIGN(8);
    KEEP(*(.isr_vector)) /* Startup code */
    . = ALIGN(8);
  } >APP

  /* The program code and other data goes into the application partition */
  .text :
  {
    . = ALIGN(8);
    *(.text)           /* .text sections (code) */
    *(.text*)          /* .text* sections (code) */
    *(.glue_7)         /* glue arm to thumb code */
    *(.glue_7t)        /* glue thumb to arm code */
    *(.eh_frame)

    KEEP (*(.init))
    KEEP (*(.fini))

    . = ALIGN(8);
    _etext = .;        /* define a global symbols at end of code */
  } >APP

  /* Constant data goes into the application partition */
  .rodata :
  {
    . = ALIGN(8);
    *(.rodata)         /* .rodata sections (constants, strings, etc.) */
    *(.rodata*)        /* .rodata* sections (constants, strings, etc.) */
    . = ALIGN(8);
  } >APP

  .ARM.extab   :
  {
  . = ALIGN(8);
  *(.ARM.extab* .gnu.linkonce.armextab.*)
  . = ALIGN(8);
  } >APP
  .ARM : {
	. = ALIGN(8);
    __exidx_start = .;
    *(.ARM.exidx*)
    __exidx_end = .;
	. = ALIGN(8);
  } >APP

  .preinit_array     :
  {
	. = ALIGN(8);
    PROVIDE_HIDDEN (__preinit_array_start = .);
    KEEP (*(.preinit_array*))
    PROVIDE_HIDDEN (__preinit_array_end = .);
	. = ALIGN(8);
  } >APP

  .init_array :
  {
	. = ALIGN(8);
    PROVIDE_HIDDEN (__init_array_start = .);
    KEEP (*(SORT(.init_array.*)))
    KEEP (*(.init_array*))
    PROVIDE_HIDDEN (__init_array_end = .);
	. = ALIGN(8);
  } >APP
  .fini_array :
  {
	. = ALIGN(8);
    PROVIDE_HIDDEN (__fini_array_start = .);
    KEEP (*(SORT(.fini_array.*)))
    KEEP (*(.fini_array*))
    PROVIDE_HIDDEN (__fini_array_end = .);
	. = ALIGN(8);
  } >APP

  /* used by the startup to initialize data */
  _sidata = LOADADDR(.data);

  /* Initialized data sections goes into RAM, load LMA copy after code */
  .data :
  {
    . = ALIGN(8);
    _sdata = .;        /* create a global symbol at data start */
    *(.data)           /* .data sections */
    *(.data*)          /* .data* sections */

    . = ALIGN(8);
    _edata = .;        /* create a global symbol at data end */
  } >RAM AT> APP

  /* Uninitialized data section */
  . = ALIGN(4);
  .bss :
  {
    /* This is used by the startup in order to initialize the .bss secion */
    _sbss = .;         /* define a global symbol at bss start */
    __bss_start__ = _sbss;
    *(.bss)
    *(.bss*)
    *(COMMON)

    . = ALIGN(4);
    _ebss = .;         /* define a global symbol at bss end */
    __bss_end__ = _ebss;
  } >RAM

  /* User_heap_stack section, used to check that there is enough RAM left */
  /* One-shot software reset request; not loaded or cleared by startup. */
  .crabit_reset_request (NOLOAD) :
  {
    KEEP(*(.crabit_reset_request))
  } >RAM
  ASSERT(SIZEOF(.crabit_reset_request) == 0 ||
         (SIZEOF(.crabit_reset_request) == 8 && ADDR(.crabit_reset_request) >= _ebss &&
          ADDR(.crabit_reset_request) + SIZEOF(.crabit_reset_request) <= _estack),
         "DFU reset ticket must occupy eight bytes outside zeroed BSS")

  ._user_heap_stack :
  {
    . = ALIGN(8);
    PROVIDE ( end = . );
    PROVIDE ( _end = . );
    . = . + _Min_Heap_Size;
    . = . + _Min_Stack_Size;
    . = ALIGN(8);
  } >RAM

  /* Remove information from the standard libraries */
  /DISCARD/ :
  {
    libc.a ( * )
    libm.a ( * )
    libgcc.a ( * )
  }

  .ARM.attributes 0 : { *(.ARM.attributes) }
}

/* Offline layout proof: every loaded byte must live in the application window. */
ASSERT(ADDR(.isr_vector) == ORIGIN(APP),
       "Vector table must start the application partition")
ASSERT(_etext <= ORIGIN(APP) + LENGTH(APP),
       "Code outgrew the application partition")
ASSERT(_sidata >= ORIGIN(APP) && _sidata + SIZEOF(.data) <= ORIGIN(APP) + LENGTH(APP),
       "RAM initializers must load inside the application partition")
