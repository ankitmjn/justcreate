// Offline document reading. Reads PNG or PDF bytes from stdin and returns text only.
#import <Foundation/Foundation.h>
#import <Vision/Vision.h>
#import <PDFKit/PDFKit.h>
#import <AppKit/AppKit.h>
#import <sys/resource.h>

static int recognize(VNImageRequestHandler *handler, NSMutableArray *rows, NSUInteger *length, BOOL preserveRows) {
    VNRecognizeTextRequest *request = [[VNRecognizeTextRequest alloc] init];
    request.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
    request.usesLanguageCorrection = NO;
    request.recognitionLanguages = @[@"en-US"];
    request.usesCPUOnly = YES;
    NSError *error = nil;
    if (![handler performRequests:@[request] error:&error]) return 2;
    NSArray *observations = request.results;
    if (preserveRows) {
        observations = [observations sortedArrayUsingComparator:^NSComparisonResult(VNRecognizedTextObservation *a, VNRecognizedTextObservation *b) {
            return [@(CGRectGetMidY(b.boundingBox)) compare:@(CGRectGetMidY(a.boundingBox))];
        }];
    }
    NSMutableArray *lines = [NSMutableArray array];
    NSMutableArray *line = nil;
    CGRect anchor = CGRectZero;
    for (VNRecognizedTextObservation *observation in observations) {
        CGRect box = observation.boundingBox;
        CGFloat overlap = MIN(CGRectGetMaxY(anchor), CGRectGetMaxY(box)) - MAX(CGRectGetMinY(anchor), CGRectGetMinY(box));
        if (!line || !preserveRows || overlap < .5 * MIN(anchor.size.height, box.size.height)) {
            line = [NSMutableArray array];
            [lines addObject:line];
            anchor = box;
        }
        [line addObject:observation];
    }
    for (NSArray *group in lines) {
        NSArray *ordered = [group sortedArrayUsingComparator:^NSComparisonResult(VNRecognizedTextObservation *a, VNRecognizedTextObservation *b) {
            return [@(a.boundingBox.origin.x) compare:@(b.boundingBox.origin.x)];
        }];
        NSMutableArray *parts = [NSMutableArray array];
        float confidence = 1;
        for (VNRecognizedTextObservation *observation in ordered) {
            VNRecognizedText *candidate = [[observation topCandidates:1] firstObject];
            if (!candidate) continue;
            *length += candidate.string.length;
            if (*length > 16000) return 3;
            confidence = MIN(confidence, candidate.confidence);
            [parts addObject:candidate.string];
        }
        if (parts.count) [rows addObject:@{@"text":[parts componentsJoinedByString:@"\t"], @"confidence":@(confidence)}];
    }
    return 0;
}

static int readPDF(NSData *data, NSMutableArray *rows, NSUInteger *length) {
    PDFDocument *document = [[PDFDocument alloc] initWithData:data];
    if (!document) return 5;
    if (document.isLocked) return 6;
    if (document.pageCount == 0) return 5;
    if (document.pageCount > 10) return 7;
    for (NSUInteger index = 0; index < document.pageCount; index++) {
        @autoreleasepool {
            PDFPage *page = [document pageAtIndex:index];
            if (!page) return 5;
            NSString *text = [page.string stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
            float confidence = 1;
            if (!text.length) {
                // Bound raster dimensions independently of the PDF's declared page size.
                NSImage *image = [page thumbnailOfSize:NSMakeSize(2200, 2800) forBox:kPDFDisplayBoxCropBox];
                CGImageRef cgImage = [image CGImageForProposedRect:NULL context:nil hints:nil];
                if (!cgImage || CGImageGetWidth(cgImage) * CGImageGetHeight(cgImage) > 20000000) return 5;
                NSMutableArray *recognized = [NSMutableArray array];
                VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCGImage:cgImage options:@{}];
                NSUInteger pageLength = 0;
                int status = recognize(handler, recognized, &pageLength, YES);
                if (status) return status;
                NSMutableArray *lines = [NSMutableArray array];
                for (NSDictionary *row in recognized) {
                    [lines addObject:row[@"text"]];
                    confidence = MIN(confidence, [row[@"confidence"] floatValue]);
                }
                text = [lines componentsJoinedByString:@"\n"];
                if (!text.length) confidence = 0;
            }
            *length += text.length;
            if (*length > 16000) return 3;
            [rows addObject:@{@"text":text ?: @"", @"confidence":@(confidence)}];
        }
    }
    return 0;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        BOOL pdf = argc == 2 && strcmp(argv[1], "--pdf") == 0;
        if (argc > 1 && !pdf) return 5;
        setpriority(PRIO_PROCESS, 0, 15);
        struct rlimit limit = {pdf ? 40 : 20, pdf ? 42 : 22}; setrlimit(RLIMIT_CPU, &limit);
        NSData *data = [[NSFileHandle fileHandleWithStandardInput] readDataToEndOfFile];
        if (!data.length || (pdf && data.length > 6 * 1024 * 1024)) return 5;
        NSMutableArray *rows = [NSMutableArray array];
        NSUInteger length = 0;
        int status = 0;
        @try {
            if (pdf) status = readPDF(data, rows, &length);
            else status = recognize([[VNImageRequestHandler alloc] initWithData:data options:@{}], rows, &length, NO);
        } @catch (NSException *exception) {
            return 5;
        }
        if (status) return status;
        NSError *error = nil;
        NSData *output = [NSJSONSerialization dataWithJSONObject:rows options:0 error:&error];
        if (!output) return 4;
        [[NSFileHandle fileHandleWithStandardOutput] writeData:output];
    }
    return 0;
}
