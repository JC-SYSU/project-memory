// New LAContext for each paid batch. Never read a password or return a reusable grant.
import Foundation
import LocalAuthentication

let input = FileHandle.standardInput.readDataToEndOfFile()
guard let reason = String(data: input, encoding: .utf8), !reason.isEmpty else {
    exit(1)
}
let context = LAContext()
context.touchIDAuthenticationAllowableReuseDuration = 0
guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) else {
    exit(1)
}
context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { approved, error in
    guard approved && error == nil else { exit(1) }
    FileHandle.standardOutput.write(Data("approved\n".utf8))
    exit(0)
}
dispatchMain()
