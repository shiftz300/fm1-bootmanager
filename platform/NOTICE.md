# FM-1 platform source

The hardware support here comes from the GPL-3.0-only fm1-dock source at revision [3ca25ae](https://github.com/joakimeriksson/fm1-dock/tree/3ca25aeeded48d57899fd2447aeeea964d8a67b6). The board port comes from Leo Kuroshita and Hügelton Instruments' Felucca, SLOOP and Dinghy, with the fm1-dock changes. The individual files carry their original notices. Boot Manager and its two standalone demonstration applications use the same board support. The XIP lower bound in `fm1_guard.h` follows each application's linked entry point. The emulator build overrides the board port's flash write range to deny all erase and program requests.

[Upstream licensing and individual credits](https://github.com/joakimeriksson/fm1-dock/blob/3ca25aeeded48d57899fd2447aeeea964d8a67b6/LICENSING.md)
