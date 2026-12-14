import Foundation

struct Message {
    let id:Int, body:String, user:Bool, time:Double
}

@main enum SharedSnapshotOracle {
    static func main() throws {
        let args=CommandLine.arguments
        precondition(args.count==5)
        let home=args[2],project=args[3],sid=args[4]
        precondition(home==ProcessInfo.processInfo.environment["HOME"])
        if args[1]=="poll" {
            var epoch=Int64.max  // Probe raw metadata changes only; Store also tracks the commit signal.
            print(ns_snapshot_changed(home,&epoch) ? "true":"false")
            return
        }
        let result=NativeRead.read(home:home,project:project,id:sid,stopped:{false})
        let report:[String:Any]
        switch result {
        case .complete(let messages,let retained):
            report=["status":"ready","retained":retained,"messages":messages.map{["body":$0.body,"user":$0.user,"time":$0.time]}]
        case .failed(_,let error):report=["status":"failed","error":error]
        case .cancelled:report=["status":"cancelled"]
        }
        FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject:report))
    }
}
