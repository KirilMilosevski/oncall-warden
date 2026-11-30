// Writes an H.264 MP4 from PNG frames on stdin, each after its length as four bytes, big endian. Used by render.mjs.
import AVFoundation
import ImageIO

let args = CommandLine.arguments
let url = URL(fileURLWithPath: args[1]), width = Int(args[2])!, height = Int(args[3])!, fps = Int32(args[4])!
try? FileManager.default.removeItem(at: url)
let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
writer.shouldOptimizeForNetworkUse = true
let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height,
    AVVideoColorPropertiesKey: [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
                                AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2,
                                AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2],
    AVVideoCompressionPropertiesKey: [AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel, AVVideoQualityKey: 0.75,
                                      AVVideoMaxKeyFrameIntervalKey: 60]])
input.expectsMediaDataInRealTime = false
let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
    kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height])
writer.add(input)
guard writer.startWriting() else { fatalError("\(writer.error!)") }
writer.startSession(atSourceTime: .zero)

func readExactly(_ n: Int) -> Data? {
    var data = Data()
    while data.count < n {
        let part = FileHandle.standardInput.readData(ofLength: n - data.count)
        if part.isEmpty { return nil }
        data.append(part)
    }
    return data
}

var frame: Int64 = 0
while let head = readExactly(4) {
    guard let png = readExactly(head.reduce(0) { $0 << 8 | Int($1) }) else { fatalError("the input ended inside a frame") }
    autoreleasepool {
        let image = CGImageSourceCreateImageAtIndex(CGImageSourceCreateWithData(png as CFData, nil)!, 0, nil)!
        while !input.isReadyForMoreMediaData {
            guard writer.status == .writing else { fatalError("\(String(describing: writer.error))") }
            usleep(2000)
        }
        var made: CVPixelBuffer?
        CVPixelBufferPoolCreatePixelBuffer(nil, adaptor.pixelBufferPool!, &made)
        let buffer = made!
        CVPixelBufferLockBaseAddress(buffer, [])
        let context = CGContext(data: CVPixelBufferGetBaseAddress(buffer), width: width, height: height, bitsPerComponent: 8,
                                bytesPerRow: CVPixelBufferGetBytesPerRow(buffer), space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        CVPixelBufferUnlockBaseAddress(buffer, [])
        guard adaptor.append(buffer, withPresentationTime: CMTime(value: frame, timescale: fps)) else { fatalError("\(writer.error!)") }
        frame += 1
    }
}
input.markAsFinished()
writer.endSession(atSourceTime: CMTime(value: frame, timescale: fps))
let done = DispatchSemaphore(value: 0)
writer.finishWriting { done.signal() }
done.wait()
guard writer.status == .completed else { fatalError("\(String(describing: writer.error))") }
