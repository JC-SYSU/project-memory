import Foundation

private final class ScanInbox {
    let feed:Feed, receive:@MainActor ([LibraryEvent])->Void
    init(_ feed:Feed,_ receive:@escaping @MainActor ([LibraryEvent])->Void){
        self.feed=feed;self.receive=receive
    }
}
extension Feed {
    private static let scanReceive:ScanReceive={ptr,rows,n in
        let box=Unmanaged<ScanInbox>.fromOpaque(ptr!).takeUnretainedValue()
        guard !box.feed.cancelled else{return false}
        func text(_ value:ScanText)->String{
            String(decoding:UnsafeBufferPointer(start:value.p,count:value.n),as:UTF8.self)
        }
        var events:[LibraryEvent]=[];events.reserveCapacity(n)
        for r in UnsafeBufferPointer(start:rows,count:n){
            switch r.kind{
            case ScanProject.rawValue:
                if r.path.p != nil{events.append(.project(Project(id:text(r.path),memories:Int(r.count),latest:r.time)))}
            case ScanSession.rawValue:
                guard r.path.p != nil,r.id.p != nil,r.client.p != nil else{continue}
                let id=text(r.id)
                events.append(.session(text(r.path),Session(id:id,title:r.title.p == nil ? id:text(r.title),client:text(r.client),time:r.time,available:r.available,first:r.first.p == nil ? "":text(r.first),last:r.last.p == nil ? "":text(r.last),lastUser:r.last_user.p == nil ? "":text(r.last_user))))
            case ScanRetryPath.rawValue:events.append(.retryPath(text(r.path)))
            case ScanIndexed.rawValue:events.append(.indexed)
            case ScanDone.rawValue:events.append(.done(Int(r.count)))
            case ScanRestored.rawValue:events.append(.restored)
            case ScanError.rawValue:events.append(.error(text(r.title)))
            default:return false
            }
        }
        DispatchQueue.main.async {box.receive(events)}
        return true
    }
    func runScan(_ roots:[String],receive:@escaping @MainActor ([LibraryEvent])->Void){
        runChangedOrScan(roots,incremental:false,fallback:nil,receive:receive)
    }
    func runChangedOrScan(_ roots:[String],incremental:Bool,fallback:(@MainActor ()->Void)?,receive:@escaping @MainActor ([LibraryEvent])->Void){
        #if SCAN_ORACLE
        let summarizeNew=CommandLine.arguments.contains("--summarize-new")
        #else
        let summarizeNew=UserDefaults.standard.string(forKey:"library.titleMode")==TitleMode.palace.rawValue
        #endif
        DispatchQueue.global(qos:.utility).async { [self] in
            guard !cancelled else{return}
            let inbox=ScanInbox(self,receive)
            let home=ProcessInfo.processInfo.environment["HOME"] ?? FileManager.default.homeDirectoryForCurrentUser.path
            let strings=roots.map { strdup($0) }
            defer { for s in strings{free(s)} }
            guard strings.allSatisfy({$0 != nil}) else{DispatchQueue.main.async {receive([.error("内存不足")])};return}
            let paths:[UnsafePointer<CChar>?]=strings.map{UnsafePointer($0)}
            withExtendedLifetime(inbox){
                let code=ns_discover(home,paths,paths.count,incremental,summarizeNew,Unmanaged.passUnretained(inbox).toOpaque(),{ptr in
                    Unmanaged<ScanInbox>.fromOpaque(ptr!).takeUnretainedValue().feed.cancelled
                },Self.scanReceive)
                if code==3 {DispatchQueue.main.async {fallback?()}}
            }
        }
    }
    #if SCAN_ORACLE
    // Previous release's typed bridge, used only as the paired benchmark control.
    func runPreviousScan(_ roots:[String],receive:@escaping @MainActor ([LibraryEvent])->Void){
        DispatchQueue.global(qos:.utility).async { [self] in
            let inbox=ScanInbox(self,receive)
            do{
                if let problem=Engine.failure{DispatchQueue.main.async {receive([.error(problem)])};return}
                let command=String(decoding:try JSONEncoder().encode(["typed-scan"]+roots),as:UTF8.self)
                if let err=reader_run_scan(command,Unmanaged.passRetained(inbox).toOpaque(),Self.scanReceive,{ptr in Unmanaged<ScanInbox>.fromOpaque(ptr!).release()}){
                    let detail=String(cString:err);free(err);DispatchQueue.main.async {receive([.error(detail)])}
                }
            }catch{DispatchQueue.main.async {receive([.error(error.localizedDescription)])}}
        }
    }
    #endif
}

import CoreServices

/// Main-queue FSEvents; buffer paths before the initial inventory starts so
/// creations during startup cannot fall between enumeration and commit.
@MainActor final class SessionWatch {
    private var stream:FSEventStreamRef?
    // FSEvents may defer a modified-file notification until its writer closes.
    // Watch recently active files directly as well, without polling or opening every historical log.
    private var writers:[String:DispatchSourceFileSystemObject]=[:],recent:[String]=[]
    private func untrack(_ path:String){
        writers.removeValue(forKey:path)?.cancel()
        recent.removeAll{$0==path}
    }
    private func track(_ path:String){
        if writers[path] != nil{return}
        let fd=open(path,O_EVTONLY|O_CLOEXEC)
        guard fd >= 0 else{return}
        if recent.count>=64,let oldest=recent.first{untrack(oldest)}
        let w=DispatchSource.makeFileSystemObjectSource(fileDescriptor:fd,eventMask:[.write,.extend,.delete,.rename,.revoke],queue:.main)
        w.setCancelHandler{close(fd)}
        w.setEventHandler{[weak self] in
            guard let self,let current=self.writers[path] else{return}
            if !current.data.intersection([.delete,.rename,.revoke]).isEmpty{self.untrack(path)}
            self.change(path)
        }
        recent.append(path);writers[path]=w;w.resume()
    }
    private let codex:String,claude:String
    private let change:(String?)->Void
    init(home:String,change:@escaping (String?)->Void){
        codex=home+"/.codex/sessions";claude=home+"/.claude/projects";self.change=change
    }
    func start()->Bool{
        var context=FSEventStreamContext(version:0,info:Unmanaged.passUnretained(self).toOpaque(),retain:nil,release:nil,copyDescription:nil)
        let flags=FSEventStreamCreateFlags(kFSEventStreamCreateFlagFileEvents|kFSEventStreamCreateFlagWatchRoot)
        let callback:FSEventStreamCallback={_,info,n,raw,flags,_ in
            let watcher=Unmanaged<SessionWatch>.fromOpaque(info!).takeUnretainedValue()
            let paths=raw.assumingMemoryBound(to:UnsafePointer<CChar>.self)
            MainActor.assumeIsolated {
                for i in 0..<n {watcher.accept(String(cString:paths[i]),flags[i])}
            }
        }
        guard let s=FSEventStreamCreate(nil,callback,&context,[codex,claude] as CFArray,FSEventStreamEventId(kFSEventStreamEventIdSinceNow),0.65,flags) else{return false}
        stream=s;FSEventStreamSetDispatchQueue(s,.main)
        if !FSEventStreamStart(s){FSEventStreamInvalidate(s);FSEventStreamRelease(s);stream=nil;return false}
        return true
    }
    private func accept(_ path:String,_ f:FSEventStreamEventFlags){
        let lost=kFSEventStreamEventFlagMustScanSubDirs|kFSEventStreamEventFlagUserDropped|kFSEventStreamEventFlagKernelDropped|kFSEventStreamEventFlagRootChanged
        if f & UInt32(lost) != 0 {change(nil);return}
        let cc=path.hasPrefix(claude+"/"), cx=path.hasPrefix(codex+"/")
        guard cc || cx else{return}
        let relative=String(path.dropFirst((cc ? claude:codex).count+1))
        let parts=relative.split(separator:"/")
        guard !parts.contains(where:{$0.hasPrefix(".")}) else{return}
        if f & UInt32(kFSEventStreamEventFlagItemIsDir) != 0 {
            if (!cc || parts.count==1) && f & UInt32(kFSEventStreamEventFlagItemRemoved|kFSEventStreamEventFlagItemRenamed) != 0 {change(nil)}
            return
        }
        if cc {
            guard parts.count==2,path.hasSuffix(".jsonl"), UUID(uuidString:String(parts[1].dropLast(6))) != nil else{return}
        } else if !path.hasSuffix(".jsonl") && !path.hasSuffix(".jsonl.zst"){return}
        if f & UInt32(kFSEventStreamEventFlagItemRemoved|kFSEventStreamEventFlagItemRenamed) != 0 {untrack(path)}
        track(path);change(path)
    }
    func stop(){for path in recent{untrack(path)};if let s=stream{FSEventStreamStop(s);FSEventStreamInvalidate(s);FSEventStreamRelease(s);stream=nil}}
}
