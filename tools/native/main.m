#import <CommonCrypto/CommonDigest.h>
// SPDX-License-Identifier: GPL-3.0-only
#import <Cocoa/Cocoa.h>
#import <AVFoundation/AVFoundation.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>

typedef struct Emulator Emulator;
extern Emulator *fm1_open(const char *, uint32_t, const char *, bool);
extern Emulator *fm1_open_package(const char *);
extern bool fm1_take_package(Emulator *, uint8_t *);
extern void fm1_close(Emulator *);
extern int fm1_advance(Emulator *, uint32_t, uint8_t *);
extern void fm1_turn(Emulator *, uint8_t, int32_t);
extern void fm1_press(Emulator *, uint8_t);
extern uint32_t fm1_requests(const Emulator *);
extern bool fm1_read_flash(const Emulator *, size_t, uint8_t *, size_t);
extern uint16_t fm1_audio_peak(const Emulator *);
extern void fm1_key(Emulator *, uint8_t, bool);
extern void fm1_midi(Emulator *, uint8_t, uint8_t, uint8_t);
extern uint32_t fm1_notes_down(const Emulator *);
extern size_t fm1_audio(Emulator *, int16_t *, size_t);

enum { EncoderSelect = 0, EncoderPresets = 6, ButtonSelect = 3, ButtonEdit = 6, ButtonHome = 8, ButtonPlay = 12 };

static int advanceFor(Emulator *emu, unsigned milliseconds)
{
    int state = 0;
    for (unsigned elapsed = 0; elapsed < milliseconds; elapsed += 10) {
        state = fm1_advance(emu, 10, NULL);
        if (state < 0) break;
        usleep(1000);
    }
    return state;
}

static int check(Emulator *emu)
{
    if (advanceFor(emu, 1600) != 0 || fm1_requests(emu) != 3) {
        fprintf(stderr, "Expected STAT, header and first page, got %u requests\n", fm1_requests(emu));
        return 1;
    }
    fm1_press(emu, ButtonHome);
    if (advanceFor(emu, 200) != 0 || fm1_requests(emu) != 3) return 2;
    fm1_press(emu, ButtonSelect);
    if (advanceFor(emu, 200) != 0 || fm1_requests(emu) != 3) return 2;
    fm1_press(emu, ButtonHome);
    if (advanceFor(emu, 1600) != 0 || fm1_requests(emu) != 6) return 2;

    fm1_turn(emu, EncoderSelect, 1);
    if (advanceFor(emu, 200) != 0 || fm1_requests(emu) != 6) return 3;
    fm1_turn(emu, EncoderSelect, 5);
    if (advanceFor(emu, 500) != 0 || fm1_requests(emu) != 7) return 3;
    fm1_press(emu, ButtonSelect);
    if (advanceFor(emu, 2700) != 1 || fm1_audio_peak(emu) < 100) return 4;
    printf("Loopback Kura: first page, one range for page two, SRAM boot, audio peak %u\n", fm1_audio_peak(emu));
    return 0;
}

static int checkSynth(Emulator *emu)
{
    if (advanceFor(emu, 1600) != 0 || fm1_requests(emu) != 3) return 1;
    for (unsigned i = 0; i < 27; ++i) fm1_key(emu, i, true);
    if (advanceFor(emu, 30) != 0 || fm1_notes_down(emu) != 0x07ffffffu) return 2;
    for (unsigned i = 0; i < 27; ++i) fm1_key(emu, i, false);
    if (advanceFor(emu, 30) != 0 || fm1_notes_down(emu)) return 3;
    fm1_press(emu, ButtonEdit);
    if (advanceFor(emu, 1600) != 0 || fm1_requests(emu) < 4) return 4;
    fm1_press(emu, ButtonSelect);
    if (advanceFor(emu, 4200) != 1) return 5;
    fm1_key(emu, 0, true);
    fm1_key(emu, 8, true);
    fm1_key(emu, 26, true);
    if (advanceFor(emu, 400) != 1 || fm1_audio_peak(emu) < 100) return 6;
    fm1_key(emu, 0, false);
    fm1_key(emu, 8, false);
    fm1_key(emu, 26, false);
    if (advanceFor(emu, 40) != 1 || fm1_notes_down(emu)) return 7;
    printf("Verified view toggle, all 27 key events, and notes on the SRAM synth (audio peak %u)\n",
           fm1_audio_peak(emu));
    return 0;
}

static int checkPackage(Emulator *emu, const char *screenshot)
{
    uint8_t rgba[240 * 240 * 4];
    unsigned firstScreen = 0;
    for (unsigned time = 100; time <= 8000; time += 100) {
        if (fm1_advance(emu, 100, rgba) < 0) return 1;
        if (!firstScreen) {
            unsigned pixels = 0;
            for (unsigned i = 0; i < sizeof rgba; i += 4)
                if (rgba[i] || rgba[i + 1] || rgba[i + 2]) ++pixels;
            if (pixels > 256) firstScreen = time;
        }
    }
    if (!firstScreen) return 2;
    if (screenshot) {
        unsigned char *planes[] = { rgba };
        NSBitmapImageRep *frame = [[NSBitmapImageRep alloc] initWithBitmapDataPlanes:planes
            pixelsWide:240 pixelsHigh:240 bitsPerSample:8 samplesPerPixel:4 hasAlpha:YES
            isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace bytesPerRow:960 bitsPerPixel:32];
        NSData *png = [frame representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
        if (![png writeToFile:[NSString stringWithUTF8String:screenshot] atomically:YES]) return 4;
    }
    fm1_press(emu, ButtonHome);
    if (fm1_advance(emu, 400, NULL) < 0) return 3;
    fm1_midi(emu, 0x99, 36, 120);
    if (fm1_advance(emu, 200, NULL) < 0) return 3;
    fm1_midi(emu, 0x89, 36, 0);
    for (unsigned note = 0; note < 24; note += 4) fm1_key(emu, note, true);
    if (fm1_advance(emu, 1000, NULL) < 0) return 3;
    for (unsigned note = 0; note < 24; note += 4) fm1_key(emu, note, false);
    if (!fm1_audio_peak(emu)) {
        fm1_press(emu, ButtonPlay);
        if (fm1_advance(emu, 2000, NULL) < 0) return 3;
    }
    printf("FWSC XIP boot: first screen by %u ms (simulated), audio peak %u\n",
           firstScreen, fm1_audio_peak(emu));
    return 0;
}

@interface LCDView : NSView
@property NSBitmapImageRep *bitmap;
@property NSImage *image;
@property Emulator *emulator;
@end

@implementation LCDView
- (instancetype)init
{
    self = [super init];
    if (self) {
        self.bitmap = [[NSBitmapImageRep alloc] initWithBitmapDataPlanes:NULL
                     pixelsWide:240 pixelsHigh:240 bitsPerSample:8 samplesPerPixel:4
                     hasAlpha:YES isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace
                     bitmapFormat:NSBitmapFormatAlphaNonpremultiplied bytesPerRow:960 bitsPerPixel:32];
        self.image = [[NSImage alloc] initWithSize:NSMakeSize(240, 240)];
        [self.image addRepresentation:self.bitmap];
        self.image.cacheMode = NSImageCacheNever;
    }
    return self;
}

- (void)drawRect:(NSRect)dirty
{
    [super drawRect:dirty];
    NSGraphicsContext.currentContext.imageInterpolation = NSImageInterpolationNone;
    [self.image drawInRect:self.bounds];
}

- (BOOL)acceptsFirstResponder { return YES; }

- (void)scrollWheel:(NSEvent *)event
{
    if (fabs(event.scrollingDeltaY) >= 0.1)
        fm1_turn(self.emulator, EncoderSelect, event.scrollingDeltaY < 0 ? 1 : -1);
}

- (void)keyDown:(NSEvent *)event
{
    switch (event.keyCode) {
    case 123: fm1_turn(self.emulator, EncoderSelect, -1); break;
    case 124: fm1_turn(self.emulator, EncoderSelect, 1); break;
    case 125: fm1_turn(self.emulator, EncoderPresets, 1); break;
    case 126: fm1_turn(self.emulator, EncoderPresets, -1); break;
    case 36: fm1_press(self.emulator, ButtonSelect); break;
    case 53: fm1_press(self.emulator, ButtonHome); break;
    case 48: fm1_press(self.emulator, ButtonEdit); break;
    default: [super keyDown:event]; break;
    }
}
@end

static const char keyboardNotes[] = "zsxdcfvbhnjmq2w3e4rt6y7ui9o";

@interface PianoView : NSView
@property Emulator *emulator;
@property uint32_t keyboardMask;
@property int mouseNote;
- (void)setComputerNote:(unsigned)note held:(BOOL)held;
- (void)releaseNotes;
@end

@implementation PianoView
- (instancetype)init
{
    self = [super init];
    if (self) _mouseNote = -1;
    return self;
}
- (BOOL)isFlipped { return YES; }

- (uint32_t)heldNotes
{
    return self.keyboardMask | (self.mouseNote < 0 ? 0u : 1u << self.mouseNote);
}

- (void)sendEdgesFrom:(uint32_t)previous
{
    uint32_t held = self.heldNotes;
    for (unsigned i = 0; i < 27; ++i) {
        if ((previous ^ held) & (1u << i)) fm1_key(self.emulator, (uint8_t)i, (held >> i) & 1u);
    }
    self.needsDisplay = YES;
}

- (void)setComputerNote:(unsigned)note held:(BOOL)held
{
    uint32_t previous = self.heldNotes;
    if (held) self.keyboardMask |= 1u << note;
    else self.keyboardMask &= ~(1u << note);
    [self sendEdgesFrom:previous];
}

- (void)releaseNotes
{
    uint32_t previous = self.heldNotes;
    self.keyboardMask = 0;
    self.mouseNote = -1;
    [self sendEdgesFrom:previous];
}

- (BOOL)black:(unsigned)note
{
    unsigned pitch = (note + 5u) % 12u; // F3 through G5.
    return pitch == 1 || pitch == 3 || pitch == 6 || pitch == 8 || pitch == 10;
}

- (NSRect)rectForNote:(unsigned)note
{
    unsigned white = 0;
    for (unsigned i = 0; i < note; ++i) if (![self black:i]) ++white;
    CGFloat w = NSWidth(self.bounds) / 16.0;
    CGFloat h = NSHeight(self.bounds);
    if ([self black:note]) return NSMakeRect((white - 0.31) * w, 0, w * 0.62, h * 0.62);
    return NSMakeRect(white * w, 0, w, h);
}

- (void)drawRect:(NSRect)dirty
{
    const uint32_t held = self.heldNotes;
    for (int black = 0; black <= 1; ++black) {
        for (unsigned note = 0; note < 27; ++note) {
            if ([self black:note] != black) continue;
            NSRect rect = NSInsetRect([self rectForNote:note], 0.6, 0.6);
            NSColor *color = (held >> note & 1u) ? [NSColor colorWithSRGBRed:0.32 green:0.83 blue:0.78 alpha:1]
                            : black ? [NSColor colorWithWhite:0.15 alpha:1] : NSColor.whiteColor;
            [color setFill];
            [[NSBezierPath bezierPathWithRoundedRect:rect xRadius:2 yRadius:2] fill];
        }
    }
}

- (void)moveMouseNote:(NSEvent *)event
{
    NSPoint point = [self convertPoint:event.locationInWindow fromView:nil];
    int next = -1;
    for (int black = 1; black >= 0 && next < 0; --black) {
        for (unsigned note = 0; note < 27; ++note) {
            if ([self black:note] == black && NSPointInRect(point, [self rectForNote:note])) {
                next = (int)note;
                break;
            }
        }
    }
    uint32_t previous = self.heldNotes;
    self.mouseNote = next;
    [self sendEdgesFrom:previous];
}

- (void)mouseDown:(NSEvent *)event { [self moveMouseNote:event]; }
- (void)mouseDragged:(NSEvent *)event { [self moveMouseNote:event]; }
- (void)mouseUp:(NSEvent *)event
{
    uint32_t previous = self.heldNotes;
    self.mouseNote = -1;
    [self sendEdgesFrom:previous];
}
@end

@interface PanelWindow : NSWindow
@property LCDView *lcd;
@property PianoView *piano;
@end

@implementation PanelWindow
- (void)sendEvent:(NSEvent *)event
{
    if ((event.type == NSEventTypeKeyDown || event.type == NSEventTypeKeyUp) &&
        !(event.modifierFlags & (NSEventModifierFlagCommand | NSEventModifierFlagControl | NSEventModifierFlagOption))) {
        switch (event.keyCode) {
        case 36: case 48: case 53: case 123: case 124: case 125: case 126:
            if (self.lcd) {
                if (event.type == NSEventTypeKeyDown) [self.lcd keyDown:event];
                return;
            }
        }
        NSString *key = event.charactersIgnoringModifiers.lowercaseString;
        if (key.length == 1 && [key characterAtIndex:0] < 128) {
            const char *note = strchr(keyboardNotes, (char)[key characterAtIndex:0]);
            if (note && *note) {
                if (!event.isARepeat) [self.piano setComputerNote:(unsigned)(note - keyboardNotes)
                                                           held:event.type == NSEventTypeKeyDown];
                return;
            }
        }
    }
    [super sendEvent:event];
}

- (void)resignKeyWindow
{
    [self.piano releaseNotes];
    [super resignKeyWindow];
}
@end

@interface App : NSObject <NSApplicationDelegate>
@property Emulator *emulator;
@property NSString *endpoint;
@property PanelWindow *window;
@property AVAudioEngine *audioEngine;
@property AVAudioPlayerNode *player;
@property AVAudioFormat *format;
@property unsigned pendingAudio;
@property LCDView *lcd;
@property NSTextField *status;
@property BOOL sloop3;
@property BOOL package;
@end

@implementation App

- (void)exportProjectBanks:(id)sender
{
    const size_t projectStart = 0x7A000, projectBytes = 2 * 0xD000;
    NSMutableData *banks = [NSMutableData dataWithLength:projectBytes];
    if (!fm1_read_flash(self.emulator, projectStart, banks.mutableBytes, projectBytes)) return;
    NSSavePanel *panel = [NSSavePanel savePanel];
    panel.nameFieldStringValue = @"sloop3-project-banks.bin";
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response) {
        if (response != NSModalResponseOK) return;
        NSError *error;
        if (![banks writeToURL:panel.URL options:NSDataWritingAtomic error:&error])
            [self.window presentError:error];
    }];
}

- (NSButton *)button:(NSString *)title action:(SEL)action
{
    NSButton *button = [NSButton buttonWithTitle:title target:self action:action];
    button.refusesFirstResponder = YES;
    button.bezelStyle = NSBezelStyleRounded;
    return button;
}

- (void)previous:(id)sender { fm1_turn(self.emulator, EncoderSelect, -1); }
- (void)next:(id)sender { fm1_turn(self.emulator, EncoderSelect, 1); }
- (void)section:(id)sender { fm1_turn(self.emulator, EncoderPresets, 1); }
- (void)select:(id)sender { fm1_press(self.emulator, ButtonSelect); }
- (void)home:(id)sender { fm1_press(self.emulator, ButtonHome); }
- (void)viewMode:(id)sender { fm1_press(self.emulator, ButtonEdit); }

- (void)startAudio
{
    self.audioEngine = [[AVAudioEngine alloc] init];
    self.player = [[AVAudioPlayerNode alloc] init];
    self.format = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:44118 channels:2];
    [self.audioEngine attachNode:self.player];
    [self.audioEngine connect:self.player to:self.audioEngine.mainMixerNode format:self.format];
    NSError *error = nil;
    if ([self.audioEngine startAndReturnError:&error]) [self.player play];
    else fprintf(stderr, "Audio unavailable: %s\n", error.localizedDescription.UTF8String);
}

- (void)playAudio
{
    int16_t samples[4096];
    size_t count = fm1_audio(self.emulator, samples, sizeof samples / sizeof samples[0]);
    if (!count || !self.audioEngine.isRunning || self.pendingAudio >= 4) return;
    AVAudioPCMBuffer *buffer = [[AVAudioPCMBuffer alloc] initWithPCMFormat:self.format
                                                           frameCapacity:(AVAudioFrameCount)(count / 2)];
    buffer.frameLength = (AVAudioFrameCount)(count / 2);
    for (size_t i = 0; i < count / 2; ++i) {
        buffer.floatChannelData[0][i] = samples[2 * i] / 32768.0f;
        buffer.floatChannelData[1][i] = samples[2 * i + 1] / 32768.0f;
    }
    ++self.pendingAudio;
    [self.player scheduleBuffer:buffer completionCallbackType:AVAudioPlayerNodeCompletionDataPlayedBack
              completionHandler:^(AVAudioPlayerNodeCompletionCallbackType type) {
        dispatch_async(dispatch_get_main_queue(), ^{ --self.pendingAudio; });
    }];
}

- (void)tick:(NSTimer *)timer
{
    int state = fm1_advance(self.emulator, 16, self.lcd.bitmap.bitmapData);
    uint8_t digest[CC_SHA256_DIGEST_LENGTH];
    if (fm1_take_package(self.emulator, digest)) {
        NSMutableString *name = [NSMutableString string];
        for (unsigned i = 0; i < sizeof digest; ++i) [name appendFormat:@"%02x", digest[i]];
        NSString *cache = NSProcessInfo.processInfo.environment[@"FM1_PREVIEW_PACKAGES"];
        NSString *path = [cache stringByAppendingPathComponent:[name stringByAppendingPathExtension:@"fwsc"]];
        NSData *data = path ? [NSData dataWithContentsOfFile:path] : nil;
        uint8_t actual[CC_SHA256_DIGEST_LENGTH];
        if (!data || data.length > 16u * 1024u * 1024u ||
            !CC_SHA256(data.bytes, (CC_LONG)data.length, actual) || memcmp(digest, actual, sizeof actual)) {
            NSAlert *alert = [[NSAlert alloc] init];
            alert.messageText = @"原版固件尚未缓存或校验失败";
            alert.informativeText = @"请从这块 Kura 重新准备模拟器固件库。";
            [alert beginSheetModalForWindow:self.window completionHandler:nil];
        } else {
            NSTask *task = [[NSTask alloc] init];
            task.executableURL = NSBundle.mainBundle.executableURL;
            task.arguments = @[@"--fwsc", path];
            NSError *error = nil;
            if (![task launchAndReturnError:&error]) [self.window presentError:error];
        }
    }
    self.lcd.needsDisplay = YES;
    if (state < 0) {
        self.status.stringValue = @"模拟器已停止。";
        [timer invalidate];
        return;
    }
    [self playAudio];
    if (self.package) {
        self.status.stringValue = @"FWSC · 模拟 NOR XIP";
    } else {
        NSString *location = state == 1 ? @"SRAM 固件" : @"启动器";
        self.status.stringValue = [NSString stringWithFormat:@"Kura  %@    ·    %@    ·    %u 次请求",
                                  self.endpoint, location, fm1_requests(self.emulator)];
    }
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification
{
    self.window = [[PanelWindow alloc] initWithContentRect:NSMakeRect(0, 0, 500, 667)
                  styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
                  backing:NSBackingStoreBuffered defer:NO];
    self.window.title = !self.package && NSProcessInfo.processInfo.environment[@"FM1_PREVIEW_PACKAGES"]
        ? [@"FM-1 固件库 · " stringByAppendingString:self.endpoint] : @"FM-1 Netboot";
    [self.window center];

    self.lcd = [[LCDView alloc] init];
    self.lcd.emulator = self.emulator;
    self.window.lcd = self.lcd;
    self.status = [NSTextField labelWithString:@"连接 Kura"];
    self.status.textColor = NSColor.secondaryLabelColor;
    NSTextField *hint = [NSTextField labelWithString:@"← → 选固件 · ↑ ↓ 换栏目 · Tab 切换视图 · Return 确认"];
    hint.textColor = NSColor.secondaryLabelColor;

    NSStackView *buttons = [NSStackView stackViewWithViews:@[
        [self button:@"←" action:@selector(previous:)], [self button:@"→" action:@selector(next:)],
        [self button:@"↓ 栏目" action:@selector(section:)], [self button:@"EDIT 视图" action:@selector(viewMode:)],
        [self button:@"SEL" action:@selector(select:)], [self button:@"HOME" action:@selector(home:)]]];
    buttons.spacing = 12;

    PianoView *piano = [[PianoView alloc] init];
    piano.emulator = self.emulator;
    piano.accessibilityLabel = @"FM-1 琴键，F3 到 G5";
    self.window.piano = piano;
    NSStackView *panel = [NSStackView stackViewWithViews:@[self.status, self.lcd, buttons, hint, piano]];
    panel.orientation = NSUserInterfaceLayoutOrientationVertical;
    panel.spacing = 16;
    panel.alignment = NSLayoutAttributeCenterX;
    panel.translatesAutoresizingMaskIntoConstraints = NO;
    NSView *content = self.window.contentView;
    [content addSubview:panel];
    [NSLayoutConstraint activateConstraints:@[
        [self.lcd.widthAnchor constraintEqualToConstant:400],
        [self.lcd.heightAnchor constraintEqualToConstant:400],
        [piano.widthAnchor constraintEqualToConstant:444],
        [piano.heightAnchor constraintEqualToConstant:94],
        [panel.centerXAnchor constraintEqualToAnchor:content.centerXAnchor],
        [panel.centerYAnchor constraintEqualToAnchor:content.centerYAnchor]
    ]];

    if (self.sloop3) {
        NSMenu *menu = [[NSMenu alloc] init];
        NSMenuItem *file = [[NSMenuItem alloc] initWithTitle:@"文件" action:nil keyEquivalent:@""];
        file.submenu = [[NSMenu alloc] initWithTitle:@"文件"];
        NSMenuItem *export = [[NSMenuItem alloc] initWithTitle:@"导出 SLOOP 工程快照…"
                                                     action:@selector(exportProjectBanks:) keyEquivalent:@""];
        export.target = self;
        [file.submenu addItem:export];
        [menu addItem:file];
        NSApp.mainMenu = menu;
    }

    [self.window makeKeyAndOrderFront:nil];
    [self.window makeFirstResponder:self.lcd];
    [NSApp activateIgnoringOtherApps:YES];
    [self startAudio];
    [NSTimer scheduledTimerWithTimeInterval:1.0/60.0 target:self selector:@selector(tick:) userInfo:nil repeats:YES];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender { return YES; }
@end

int main(int argc, char **argv)
{
    @autoreleasepool {
        bool checkFwsc = (argc == 3 || argc == 4) && !strcmp(argv[1], "--check-fwsc");
        bool package = checkFwsc || (argc == 3 && !strcmp(argv[1], "--fwsc"));
        if (!package && argc != 4 && argc != 5) return 64;
        bool sloop3 = argc == 5 && !strcmp(argv[4], "--sloop3");
        Emulator *emu = package ? fm1_open_package(argv[2]) :
            fm1_open(argv[1], (uint32_t)strtoul(argv[2], NULL, 16), argv[3], sloop3);
        if (!emu) return 65;
        int result = 0;
        if (checkFwsc) {
            result = checkPackage(emu, argc == 4 ? argv[3] : NULL);
        } else if (argc == 5 && !strcmp(argv[4], "--check")) {
            result = check(emu);
        } else if (argc == 5 && !strcmp(argv[4], "--check-synth")) {
            result = checkSynth(emu);
        } else {
            [NSApplication sharedApplication];
            [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
            App *app = [[App alloc] init];
            app.emulator = emu;
            app.sloop3 = sloop3;
            app.package = package;
            if (!package) app.endpoint = [NSString stringWithUTF8String:argv[3]];
            NSApp.delegate = app;
            [NSApp run];
        }
        fm1_close(emu);
        return result;
    }
}
