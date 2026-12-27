#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// Each request is single-use. nil means pending; only zero is success.
@interface YDBiometricRequest : NSObject
@property(nonatomic, readonly, nullable) NSNumber *outcome;
- (void)beginWithReason:(NSString *)reason
                 marker:(NSURL *)marker
            interactive:(BOOL)interactive NS_SWIFT_NAME(begin(reason:marker:interactive:));
- (void)cancel;
@end

NS_ASSUME_NONNULL_END
