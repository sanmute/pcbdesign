/*
 * Synthetic STM32F103 firmware for the firmware evidence stage.
 *
 * Written for this project, not dumped from a chip. It behaves like a small
 * sensor node: LED on PC13, console on USART1, a BME280 on I2C1, an SSD1306
 * OLED on the same bus, one PWM channel on TIM3 and one ADC1 channel. It uses
 * no SPI and no USB, so those flags must not fire.
 *
 * Everything is in one section and every pointer is written as
 * FLASH + (label - vectors), so the assembler resolves it and no linker is
 * needed. Handlers are .thumb_func labels, which already carry the Thumb
 * bit, so the vector macro adds nothing to them. Build with
 * tools/make_sample_firmware.py.
 */
        .syntax unified
        .cpu cortex-m3
        .thumb
        .text

        .equ FLASH,     0x08000000
        .equ SRAM_TOP,  0x20005000
        .equ RCC,       0x40021000
        .equ GPIOA,     0x40010800
        .equ GPIOC,     0x40011000
        .equ USART1,    0x40013800
        .equ I2C1,      0x40005400
        .equ TIM3,      0x40000400
        .equ ADC1,      0x40012400
        .equ BME280_ADDR,  0x76
        .equ SSD1306_ADDR, 0x3C

        .macro VEC label
        .word FLASH + (\label - vectors)
        .endm

vectors:
        .word SRAM_TOP
        VEC reset_handler
        VEC nmi_handler
        VEC hardfault_handler
        VEC default_handler
        VEC default_handler
        VEC default_handler
        .word 0, 0, 0, 0
        VEC default_handler
        VEC default_handler
        .word 0
        VEC default_handler
        VEC systick_handler
        .rept 60
        VEC default_handler
        .endr

        .thumb_func
reset_handler:
        ldr     r0, =RCC
        ldr     r1, =0x00004215
        str     r1, [r0, #0x18]
        ldr     r1, =0x00200002
        str     r1, [r0, #0x1C]
        bl      gpio_init
        bl      usart_init
        bl      i2c_init
        bl      pwm_init
        bl      adc_init
        ldr     r0, =FLASH + (str_banner - vectors)
        bl      usart_puts
        bl      bme280_init
        bl      ssd1306_init
main_loop:
        bl      adc_read
        ldr     r1, =TIM3
        str     r0, [r1, #0x34]
        bl      bme280_read
        ldr     r0, =FLASH + (str_reading - vectors)
        bl      usart_puts
        bl      led_toggle
        b       main_loop
        .ltorg

        .thumb_func
gpio_init:
        ldr     r0, =GPIOA
        ldr     r1, =0x4444B4B4
        str     r1, [r0, #0x00]
        ldr     r1, =0x444444B4
        str     r1, [r0, #0x04]
        ldr     r0, =GPIOC
        ldr     r1, =0x44344444
        str     r1, [r0, #0x04]
        bx      lr
        .ltorg

        .thumb_func
led_toggle:
        ldr     r0, =GPIOC
        ldr     r1, [r0, #0x0C]
        eor     r1, r1, #0x2000
        str     r1, [r0, #0x0C]
        bx      lr
        .ltorg

        .thumb_func
usart_init:
        ldr     r0, =USART1
        movw    r1, #0x271
        str     r1, [r0, #0x08]
        movw    r1, #0x200C
        str     r1, [r0, #0x0C]
        bx      lr
        .ltorg

        .thumb_func
usart_putc:
        ldr     r1, =USART1
1:      ldr     r2, [r1, #0x00]
        tst     r2, #0x80
        beq     1b
        str     r0, [r1, #0x04]
        bx      lr
        .ltorg

        .thumb_func
usart_puts:
        push    {r4, lr}
        mov     r4, r0
1:      ldrb    r0, [r4], #1
        cbz     r0, 2f
        bl      usart_putc
        b       1b
2:      pop     {r4, pc}

        .thumb_func
i2c_init:
        ldr     r0, =I2C1
        movs    r1, #36
        str     r1, [r0, #0x04]
        movs    r1, #180
        str     r1, [r0, #0x1C]
        movs    r1, #37
        str     r1, [r0, #0x20]
        movs    r1, #1
        str     r1, [r0, #0x00]
        bx      lr
        .ltorg

        .thumb_func
i2c_write_reg:
        ldr     r3, =I2C1
        ldr     r12, [r3, #0x00]
        orr     r12, r12, #0x100
        str     r12, [r3, #0x00]
1:      ldr     r12, [r3, #0x14]
        tst     r12, #1
        beq     1b
        lsls    r0, r0, #1
        str     r0, [r3, #0x10]
1:      ldr     r12, [r3, #0x14]
        tst     r12, #2
        beq     1b
        ldr     r12, [r3, #0x18]
        str     r1, [r3, #0x10]
1:      ldr     r12, [r3, #0x14]
        tst     r12, #0x80
        beq     1b
        str     r2, [r3, #0x10]
1:      ldr     r12, [r3, #0x14]
        tst     r12, #0x04
        beq     1b
        ldr     r12, [r3, #0x00]
        orr     r12, r12, #0x200
        str     r12, [r3, #0x00]
        bx      lr
        .ltorg

        .thumb_func
i2c_read_byte:
        ldr     r3, =I2C1
1:      ldr     r12, [r3, #0x14]
        tst     r12, #0x40
        beq     1b
        ldr     r0, [r3, #0x10]
        bx      lr
        .ltorg

        .thumb_func
bme280_init:
        push    {lr}
        movs    r0, #BME280_ADDR
        movs    r1, #0xF2
        movs    r2, #0x01
        bl      i2c_write_reg
        movs    r0, #BME280_ADDR
        movs    r1, #0xF4
        movs    r2, #0x27
        bl      i2c_write_reg
        bl      i2c_read_byte
        cmp     r0, #0x60
        beq     1f
        ldr     r0, =FLASH + (str_bme_missing - vectors)
        bl      usart_puts
1:      pop     {pc}
        .ltorg

        .thumb_func
bme280_read:
        push    {lr}
        movs    r0, #BME280_ADDR
        movs    r1, #0xF7
        movs    r2, #0
        bl      i2c_write_reg
        bl      i2c_read_byte
        pop     {pc}

        .thumb_func
ssd1306_init:
        push    {r4, r5, lr}
        ldr     r4, =FLASH + (ssd1306_init_seq - vectors)
        movs    r5, #8
1:      movs    r0, #SSD1306_ADDR
        movs    r1, #0x00
        ldrb    r2, [r4], #1
        bl      i2c_write_reg
        subs    r5, r5, #1
        bne     1b
        ldr     r0, =FLASH + (str_oled - vectors)
        bl      usart_puts
        pop     {r4, r5, pc}
        .ltorg

        .thumb_func
pwm_init:
        ldr     r0, =TIM3
        movs    r1, #71
        str     r1, [r0, #0x28]
        movw    r1, #999
        str     r1, [r0, #0x2C]
        movs    r1, #0x68
        str     r1, [r0, #0x18]
        movs    r1, #0x01
        str     r1, [r0, #0x20]
        movs    r1, #0x81
        str     r1, [r0, #0x00]
        bx      lr
        .ltorg

        .thumb_func
adc_init:
        ldr     r0, =ADC1
        movs    r1, #0x07
        str     r1, [r0, #0x10]
        movs    r1, #0x00
        str     r1, [r0, #0x34]
        movs    r1, #0x01
        str     r1, [r0, #0x08]
        bx      lr
        .ltorg

        .thumb_func
adc_read:
        ldr     r1, =ADC1
        ldr     r2, [r1, #0x08]
        orr     r2, r2, #0x00400000
        str     r2, [r1, #0x08]
1:      ldr     r2, [r1, #0x00]
        tst     r2, #0x02
        beq     1b
        ldr     r0, [r1, #0x4C]
        bx      lr
        .ltorg

        .thumb_func
systick_handler:
        bx      lr

        .thumb_func
nmi_handler:
        b       nmi_handler

        .thumb_func
hardfault_handler:
        ldr     r0, =FLASH + (str_fault - vectors)
        bl      usart_puts
1:      b       1b
        .ltorg

        .thumb_func
default_handler:
        b       default_handler

        .balign 4
ssd1306_init_seq:
        .byte 0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0x8D, 0x14, 0xAF
str_banner:
        .asciz "sample-node fw 0.1 (synthetic test image)\r\n"
str_reading:
        .asciz "Temp %d.%02d C  Pressure %lu Pa\r\n"
str_bme_missing:
        .asciz "BME280 not found on I2C1\r\n"
str_oled:
        .asciz "SSD1306 128x64 OLED ready\r\n"
str_fault:
        .asciz "HardFault: halting\r\n"
        .balign 4
