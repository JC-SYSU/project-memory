import Foundation
// Run only against an explicitly supplied fixture HOME, never real discovery roots.
@main enum Oracle{
    struct Row:Encodable {let text:String,user:Bool,bits:String}
    struct Report:Encodable {let native:Bool,status:String,rows:[Row]}
    @MainActor static func main()async throws{
        if CommandLine.arguments[1]=="generate-titles"{
            let a=CommandLine.arguments
            precondition(ProcessInfo.processInfo.environment["HOME"]==a[2] && a[2].hasPrefix("/"))
            precondition(ProcessInfo.processInfo.environment["PROJECT_MEMORY_BASE_URL"]?.hasPrefix("http://127.0.0.1:")==true)
            let service=PalaceTitles();await service.refresh(generate:true)
            print(service.status);return
        }
        if CommandLine.arguments[1]=="memory-check"{
            let a=CommandLine.arguments,feed=Feed()
            precondition(a[2].hasPrefix(ProcessInfo.processInfo.environment["HOME"]!+"/"))
            let rows:[[String:Any]]=await withCheckedContinuation{c in
                if a.count>3{
                    feed.readEvidence(a[2],a[3]){rows in c.resume(returning:rows.map{["kind":"excerpt","title":$0.text,"client":$0.role=="你" ? "user":"assistant","count":$0.id,"available":$0.source]})}
                }else{
                    feed.readNotes(a[2]){notes,failure in
                        precondition(failure==nil)
                        c.resume(returning:notes.map{["kind":"note","id":$0.id,"title":$0.title,"body":$0.body,"status":$0.status,"time":$0.date.timeIntervalSince1970]})
                    }
                }
            }
            FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject:rows));return
        }
        if CommandLine.arguments[1]=="snapshot-selection"{try await ScanOracle.selection();return}
        if CommandLine.arguments[1]=="snapshot-poll"{try await ScanOracle.polling();return}
        if CommandLine.arguments[1]=="live-sessions"{try await ScanOracle.live();return}
        if CommandLine.arguments[1]=="scan-snapshot"{try await ScanOracle.snapshot();return}
        if CommandLine.arguments[1]=="scan-check"{try await ScanOracle.run();return}
        let args=CommandLine.arguments,home=args[1],project=args[2],sid=args[3]
        precondition(ProcessInfo.processInfo.environment["HOME"]==home)
        let result=NativeRead.read(home:home,project:project,id:sid,stopped:{false})
        let native:Bool;if case .complete=result{native=true}else{native=false}
        let lib=Library()
        lib.accept([Wire(kind:"project",path:project),Wire(kind:"session",path:project,id:sid,client:"codex",available:true),Wire(kind:"done")])
        lib.chooseSession(sid)
        let end=ContinuousClock.now.advanced(by:.seconds(15))
        while lib.reading=="正在读取对话…" && ContinuousClock.now<end{try await Task.sleep(for:.milliseconds(2))}
        let report=Report(native:native,status:lib.reading,rows:lib.messages.map{Row(text:$0.body,user:$0.user,bits:String($0.time.bitPattern))})
        FileHandle.standardOutput.write(try JSONEncoder().encode(report))
    }
}
