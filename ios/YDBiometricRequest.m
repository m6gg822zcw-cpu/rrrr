#import "YDBiometricRequest.h"
#import <LocalAuthentication/LocalAuthentication.h>

// This object is owned by one foreground verification. The framework's private
// reply queue never calls Swift, touches the UI or re-enters LocalAuthentication.
@implementation YDBiometricRequest {
    LAContext *_context;
    BOOL _started;
    BOOL _stopped;
    NSNumber *_result;
}

- (NSNumber *)outcome {
    @synchronized (self) { return _result; }
}

- (void)beginWithReason:(NSString *)reason marker:(NSURL *)marker interactive:(BOOL)interactive {
    if (_started || _stopped) return;
    _started = YES;
    if (![NSThread isMainThread] || !reason.length || !marker.isFileURL) {
        _result = @(-10001);
        return;
    }
    LAContext *context = [[LAContext alloc] init];
    _context = context;
    context.interactionNotAllowed = !interactive;
    __weak YDBiometricRequest *weakRequest = self;
    [context evaluatePolicy:LAPolicyDeviceOwnerAuthenticationWithBiometrics
            localizedReason:reason
                      reply:^(BOOL success, NSError *error) {
        @autoreleasepool {
            YDBiometricRequest *request = weakRequest;
            if (!request) return;
            NSInteger status = -10002;
            if (success && error == nil && interactive) {
                status = 0;
            } else if (!success && error && [error.domain isEqualToString:LAErrorDomain] && error.code < 0) {
                status = error.code;
            }
            @synchronized (request) {
                if (request->_stopped || request->_result != nil) return;
                // Record only an enum, never a prompt or user-specific value.
                [@"G10" writeToURL:marker atomically:YES encoding:NSUTF8StringEncoding error:NULL];
                request->_result = @(status);
            }
        }
    }];
}

// Signal invalidation outside the lock, and only for a request still pending.
// A late result can never authorize a subsequent attempt.
- (void)cancel {
    BOOL inFlight = NO;
    @synchronized (self) {
        if (_stopped) return;
        _stopped = YES;
        inFlight = _result == nil;
        _result = @(LAErrorAppCancel);
    }
    if (inFlight) [_context invalidate];
    _context = nil;
}
@end
