import Foundation
import PDFKit
guard let pdf = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])), !pdf.isLocked, pdf.pageCount <= 60 else { exit(1) }
for index in 0..<pdf.pageCount {
    print(pdf.page(at: index)?.string ?? "")
}
