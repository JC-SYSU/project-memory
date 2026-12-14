import Foundation

enum ScanOracle {
    struct Snapshot:Equatable {
        struct Row:Equatable {let id,title,client:String, time:Double, available:Bool}
        struct Group:Equatable {let path:String, memories:Int, latest:Double, rows:[Row], sources:String}
        let selected,status:String, groups:[Group]
    }
    @MainActor static func live() async throws {
        let home=CommandLine.arguments[2],fm=FileManager.default
        precondition(home==ProcessInfo.processInfo.environment["HOME"] && home.contains("reader-live."))
        let p=home+"/projects/main",cc=home+"/.claude/projects/test",cx=home+"/.codex/sessions"
        for d in [p,cc,cx]{try fm.createDirectory(atPath:d,withIntermediateDirectories:true)}
        let lib=Library();lib.start();defer{lib.stop()}
        func wait(_ label:String,_ condition:()->Bool)async throws{
            for _ in 0..<200{if condition(){return};try await Task.sleep(for:.milliseconds(100))}
            throw NSError(domain:label+" · "+lib.status,code:1)
        }
        func line(_ row:[String:Any])throws->Data{try JSONSerialization.data(withJSONObject:row)+Data([10])}
        func ccLine(_ msg:String,_ timestamp:String="2026-11-30T10:00:00Z")throws->Data{try line(["type":"user","origin":["kind":"human"],"cwd":p,"timestamp":timestamp,"message":["content":msg]])}
        try await wait("startup"){!lib.indexing}
        let id=UUID().uuidString.lowercased(), file=URL(fileURLWithPath:cc+"/"+id+".jsonl")
        try Data().write(to:file)
        try await Task.sleep(for:.seconds(2))
        precondition(!lib.hasSessions(p))
        let h=try FileHandle(forWritingTo:file);defer{try? h.close()}
        let begin=ContinuousClock.now
        try h.write(contentsOf:ccLine("first"))
        try await wait("Claude first message while file remains open"){lib.hasSessions(p)}
        lib.choose(p);precondition(lib.sessions.contains{$0.id==id && $0.lastUser=="first"})
        print("Claude admission latency:",begin.duration(to:.now))

        let sid=UUID().uuidString.lowercased()
        for (i,source) in [(sid,"vscode"),(UUID().uuidString.lowercased(),"exec"),(UUID().uuidString.lowercased(),"subagent")]{
            let data=try line(["type":"session_meta","payload":["id":i,"cwd":p,"source":source]]) + line(["type":"event_msg","timestamp":"2026-11-30T10:01:00Z","payload":["type":"user_message","message":"Codex"]])
            try data.write(to:URL(fileURLWithPath:cx+"/"+i+".jsonl"))
        }
        try await wait("Codex initially newer"){lib.sessions.first?.id==sid}
        try h.write(contentsOf:ccLine("second","2026-11-30T10:02:00Z"))
        try await wait("Claude append moves above Codex"){
            lib.sessions.first?.id==id && lib.sessions.first?.lastUser=="second"
        }
        precondition(lib.sessions.count==2)
        try fm.removeItem(at:file)
        try await wait("deleted Claude source"){lib.sessions.contains{$0.id==id && !$0.available} && !lib.indexing}
        lib.chooseSession(id);await drainReads()
        precondition(lib.messages.last?.body=="second" && lib.reading.contains("显示已保存"))
        print("Live watcher: open Claude, append, Codex admission/exclusions, deletion passed without restart.")
    }
    @MainActor static func polling() async throws {
        let a=CommandLine.arguments,home=a[2],project=home+"/projects/poll"
        precondition(home==ProcessInfo.processInfo.environment["HOME"] && home.contains("reader-poll."))
        let root=home+"/.claude/projects/poll"
        for d in [root,project]{try FileManager.default.createDirectory(atPath:d,withIntermediateDirectories:true)}
        let id=UUID().uuidString.lowercased(),source=URL(fileURLWithPath:root+"/"+id+".jsonl")
        func append(_ value:String)throws{
            let bytes=try JSONSerialization.data(withJSONObject:["type":"user","origin":["kind":"human"],
                "cwd":project,"timestamp":"2026-12-12T00:00:00Z","message":["content":value]]) + Data([10])
            if !FileManager.default.fileExists(atPath:source.path){try bytes.write(to:source);return}
            let f=try FileHandle(forWritingTo:source);defer{try? f.close()}
            try f.seekToEnd();try f.write(contentsOf:bytes)
        }
        let lib=Library()
        func wait(_ label:String,_ condition:()->Bool)async throws{
            for _ in 0..<100{if condition(){return};try await Task.sleep(for:.milliseconds(100))}
            throw NSError(domain:label+" · "+lib.status,code:1)
        }
        try append("initial")
        lib.start(watchEvents:false)
        defer{lib.stop()}
        try await wait("initial inventory"){!lib.indexing && lib.sessions.first?.lastUser=="initial"}
        var begin=ContinuousClock.now
        try append("detected by poll")
        try await wait("source change without FSEvents"){!lib.indexing && lib.sessions.first?.lastUser=="detected by poll"}
        print("Library source poll:",begin.duration(to:.now))
        lib.chooseSession(id);await drainReads()
        precondition(lib.messages.last?.body=="detected by poll")
        try append("produced by MCP helper")
        let helper=Process()
        helper.executableURL=URL(fileURLWithPath:a[3]);helper.arguments=["refresh",home,project]
        helper.standardOutput=FileHandle.nullDevice
        try helper.run();helper.waitUntilExit()
        precondition(helper.terminationStatus==0)
        begin = .now
        try await wait("shared commit without FSEvents"){!lib.indexing && lib.messages.last?.body=="produced by MCP helper"}
        print("Library received helper commit:",begin.duration(to:.now))
        lib.stop()
        try append("must not update after stop")
        try await Task.sleep(for:.seconds(4))
        precondition(lib.messages.last?.body=="produced by MCP helper" && !lib.indexing)
        print("Library polling, next read, external commit signal and stop passed.")
    }
    @MainActor static func snapshot()async throws{
        let a=CommandLine.arguments, root=a[3], feed=Feed()
        precondition(ProcessInfo.processInfo.environment["HOME"]==a[2] && root.hasPrefix(a[2]+"/"))
        var rows:[[String:Any]]=[]
        await withCheckedContinuation{(c:CheckedContinuation<Void,Never>) in
            feed.runScan([root]){batch in
                for event in batch{
                    switch event {
                    case .project(let p):rows.append(["kind":"project","path":p.id,"time":p.latest,"count":p.memories])
                    case .session(let p,let s):
                        if a.contains("--names"){rows.append(["kind":"names","id":s.id,"first":s.displayTitle(.first),"last":s.displayTitle(.last),"lastUser":s.displayTitle(.lastUser)])}
                        rows.append(["kind":"session","path":p,"id":s.id,"client":s.client,"title":s.title,"time":s.time,"available":s.available])
                    case .retryPath:preconditionFailure("unexpected retry during full scan")
                    case .restored:rows.removeAll()
                    case .indexed:rows.append(["kind":"indexed"])
                    case .done(let n):rows.append(["kind":"done","count":n]);c.resume()
                    case .error(let detail):rows.append(["kind":"error","detail":detail]);c.resume()
                    }
                }
            }
        }
        FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject:rows))
    }
    // Drain the serial reader and then its main-queue publication, without
    // relying on a sleep or on a loading label (refresh keeps old text visible).
    @MainActor static func drainReads() async {
        await withCheckedContinuation { (c:CheckedContinuation<Void,Never>) in
            Engine.reads.async { DispatchQueue.main.async { c.resume() } }
        }
    }
    @MainActor static func selection() async throws {
        let a=CommandLine.arguments, home=a[2], path=a[3], sid=a[4], other=a[5]
        precondition(home==ProcessInfo.processInfo.environment["HOME"] && path.hasPrefix(home+"/") && a[6].hasPrefix(home+"/.codex/sessions/"))
        let lib=Library(), project=LibraryEvent.project(Project(id:path,memories:0,latest:0))
        func row(_ id:String,_ available:Bool=true)->LibraryEvent {
            .session(path,Session(id:id,title:id,client:"codex",time:1,available:available))
        }
        func staged(_ events:[LibraryEvent]){
            lib.consumeScan([.restored,project]+events)
        }
        lib.consumeScan([project,row(sid),row(other)])
        lib.chooseSession(sid);await drainReads()
        let empty=path+"/empty"
        lib.consumeScan([.project(Project(id:empty,memories:1,latest:0))])
        let periods=RowPeriods()
        precondition(lib.projectsSections([empty],periods,hideEmpty:true).flatMap(\.items).map(\.id)==[path])
        precondition(Set(lib.projectsSections([empty],periods).flatMap(\.items).map(\.id))==[path,empty])
        let revision=lib.transcriptRevision
        precondition(lib.messages.count==2)
        staged([row(sid),row(other)]);lib.consumeScan([.done(0)]);await drainReads()
        precondition(lib.sid==sid && lib.transcriptRevision==revision)
        let f=try FileHandle(forWritingTo:URL(fileURLWithPath:a[6]))
        try f.seekToEnd()
        try f.write(contentsOf:Data(#"{"type":"event_msg","timestamp":"2026-11-25T20:00:01Z","payload":{"type":"user_message","message":"UI append"}}"#.utf8) + Data([10]))
        try f.close()
        staged([row(sid),row(other)]);lib.consumeScan([.done(0)]);await drainReads()
        precondition(lib.messages.last?.body=="UI append" && lib.transcriptRevision==revision+1)
        staged([row(sid,false),row(other)])
        precondition(lib.currentSession?.available==true && lib.messages.count==3)
        lib.consumeScan([.done(1)])
        await drainReads()
        precondition(lib.sid==sid && lib.messages.last?.body=="UI append")
        staged([row(sid),row(other)]);lib.consumeScan([.done(0)]);lib.chooseSession(other)
        await drainReads()
        precondition(lib.sid==other && lib.messages.count==1 && lib.messages[0].body != "UI append")
        staged([row(sid)]);lib.consumeScan([.error("fixture failed commit")])
        await drainReads()
        precondition(lib.sid==other && lib.currentSession != nil && lib.messages.count==1)
        staged([row(sid)]);lib.consumeScan([.done(0)])
        precondition(lib.sid.isEmpty && lib.messages.isEmpty && lib.path==path)
    }
    @MainActor static func run()async throws{
        let args=CommandLine.arguments, home=args[2],root=args[3], count=Int(args[4])!
        precondition(ProcessInfo.processInfo.environment["HOME"]==home && root.hasPrefix(home+"/"))
        var reference:Snapshot?
        for round in 0...10{
            for typed in (round.isMultiple(of:2) ? [false,true]:[true,false]){
                let lib=Library(),feed=Feed(),start=DispatchTime.now().uptimeNanoseconds
                var first=0.0, indexed=0.0, finished=0.0, publishes=0
                func elapsed()->Double{Double(DispatchTime.now().uptimeNanoseconds-start)*1e-6}
                func record(_ ready:Bool){
                    publishes+=1
                    if first==0 && !lib.sessions.isEmpty{first=elapsed()}
                    if ready{indexed=elapsed()}
                    if !lib.indexing && finished==0{finished=elapsed()}
                }
                await withCheckedContinuation{(c:CheckedContinuation<Void,Never>) in
                    var ended=false
                    let run=typed ? feed.runScan:feed.runPreviousScan
                    run([root]){events in
                        lib.consumeScan(events)
                        record(events.contains{if case .indexed=$0{return true};return false})
                        if !lib.indexing && !ended{ended=true;c.resume()}
                    }
                }
                precondition(first>0 && indexed>=first && finished>=indexed-0.1 && publishes>2)
                let selected=lib.path
                let groups=lib.projects.map{p->Snapshot.Group in
                    lib.choose(p.id)
                    return .init(path:p.id,memories:p.memories,latest:p.latest,
                        rows:lib.sessions.map{.init(id:$0.id,title:$0.title,client:$0.client,time:$0.time,available:$0.available)},
                        sources:lib.sessionSources)
                }
                let result=Snapshot(selected:selected,status:lib.status,groups:groups)
                precondition(groups.count==2 && groups.flatMap(\.rows).count==count+1)
                precondition(groups.flatMap(\.rows).allSatisfy{$0.available})
                precondition(lib.status.contains("部分位置或文件不可读"))
                if let reference{precondition(reference==result)}else{reference=result}
                print(round,typed ? "native":"previous",first,indexed,finished,separator:"\t")
            }
        }
    }
}
