import AppKit
import SwiftUI

struct Wire: Decodable {
    let kind: String
    var body:String?, status:String?
    var path: String?, id: String?, client: String?, title: String?, time: Double?, count: Int?, available: Bool?
}
struct Project: Identifiable {
    let id: String
    let memories:Int
    var latest: Double
    let name:String
    init(id:String,memories:Int,latest:Double){
        self.id=id;self.memories=memories;self.latest=latest
        name=URL(fileURLWithPath:id).lastPathComponent
    }
}
enum TitleMode:String, CaseIterable {case lastUser="用户发出的最后一条消息",first="开头第一条消息",last="最新最后一条消息",palace="记忆宫殿概括"}
struct Session: Identifiable {
    let id, title, client: String
    let time: Double, available: Bool
    var first="",last="",lastUser=""
    func displayTitle(_ mode:TitleMode,summary:String?=nil)->String{
        let opening=first.isEmpty ? (title.isEmpty ? String(id.prefix(8)):title):first
        switch mode {case .lastUser:return lastUser.isEmpty ? String(id.prefix(8)):lastUser;case .first:return opening;case .last:return last.isEmpty ? opening:last;case .palace:return summary ?? opening}
    }
    var author: String { client == "codex" ? "Codex" : "Claude Code" }
}
enum LibraryEvent {
    case project(Project), session(String,Session), indexed, restored, retryPath(String), done(Int), error(String)
    init?(_ e:Wire){
        switch e.kind{
        case "project":
            guard let p=e.path else{return nil}
            self = .project(Project(id:p,memories:e.count ?? 0,latest:e.time ?? 0))
        case "session":
            guard let p=e.path,let id=e.id,let client=e.client else{return nil}
            self = .session(p,Session(id:id,title:e.title ?? id,client:client,time:e.time ?? 0,available:e.available ?? false))
        case "indexed":self = .indexed
        case "done":self = .done(e.count ?? 0)
        case "error":self = .error(e.title ?? "未知错误")
        default:return nil
        }
    }
}
enum RowBucket:String,CaseIterable{
    case pinned="置顶",today="今天",yesterday="昨天",week="本周",lastWeek="上周",older="更早"
}

struct RowPeriods:Equatable{
    let today,yesterday,week,lastWeek:TimeInterval
    init(now:Date=Date(),calendar:Calendar = .autoupdatingCurrent){
        var cal=calendar;cal.firstWeekday=2 // Monday, in the reader's local time zone.
        let day=cal.startOfDay(for:now),start=cal.dateInterval(of:.weekOfYear,for:day)!.start
        today=day.timeIntervalSince1970;yesterday=cal.date(byAdding:.day,value:-1,to:day)!.timeIntervalSince1970
        week=start.timeIntervalSince1970;lastWeek=cal.date(byAdding:.weekOfYear,value:-1,to:start)!.timeIntervalSince1970
    }
    func bucket(_ time:TimeInterval,pinned:Bool)->RowBucket{
        if pinned{return .pinned}
        guard time>0 else{return .older}
        if time>=today{return .today}
        if time>=yesterday{return .yesterday}
        if time>=week{return .week}
        if time>=lastWeek{return .lastWeek}
        return .older
    }
}

struct RowSection<Item>:Identifiable{
    let id:RowBucket?, items:[Item]
}

final class RowSections<Item:Identifiable> where Item.ID==String{
    private var lastRevision:Int?, lastPins:Set<String>=[], lastPeriods:RowPeriods?
    private var sections:[RowSection<Item>]=[]
    func grouped(_ items:[Item],revision:Int,pins:Set<String>,periods:RowPeriods,time:(Item)->Double)->[RowSection<Item>]{
        if revision==lastRevision && periods==lastPeriods && pins==lastPins{return sections}
        let buckets=Dictionary(grouping:items){periods.bucket(time($0),pinned:pins.contains($0.id))}
        sections=RowBucket.allCases.compactMap{key in buckets[key].map{RowSection(id:key,items:$0)}}
        lastRevision=revision;lastPins=pins;lastPeriods=periods
        return sections
    }
}

// Pins belong to the reader, not the indexed databases. The same session ID
// may occur in two projects; pinning one must not affect the other.
@MainActor final class ReaderPins:ObservableObject{
    private let defaults:UserDefaults
    @Published private(set) var projects:Set<String>
    @Published private(set) var sessions:[String:Set<String>]
    init(defaults:UserDefaults = .standard){
        self.defaults=defaults
        projects=Set(defaults.stringArray(forKey:"pins.projects") ?? [])
        sessions=(defaults.dictionary(forKey:"pins.sessions") as? [String:[String]] ?? [:]).mapValues{Set($0)}
    }
    func toggleProject(_ path:String){
        if !projects.insert(path).inserted{projects.remove(path)}
        defaults.set(projects.sorted(),forKey:"pins.projects")
    }
    func toggleSession(_ id:String,in path:String){
        var ids=sessions[path] ?? []
        if !ids.insert(id).inserted{ids.remove(id)}
        sessions[path]=ids.isEmpty ? nil:ids
        defaults.set(sessions.mapValues{$0.sorted()},forKey:"pins.sessions")
    }
}
struct Message: Identifiable, Equatable {
    let id: Int, body: String, user: Bool, time: Double
}

// Only this signed app opens the project libraries and transcripts. The runtime
// loads from its sealed resources, not a venv, shell, or working directory.
enum Engine {
#if SCAN_ORACLE || !NATIVE_TRANSCRIPT
    static let failure: String? = {
        guard let path=Bundle.main.resourceURL?.path else{return "缺少读取引擎资源"}
        guard let err=reader_initialize(path) else{return nil}
        defer {free(err)}
        return String(cString:err)
    }()
#endif
    static let reads=DispatchQueue(label:"local.memorypalace.reader.messages",qos:.userInitiated)
}
#if !NATIVE_TRANSCRIPT
private final class EventSink {
    #if RUST_MESSAGE_BATCH
    var batchMessages=false
    #endif
    let decoder=JSONDecoder()
    let feed: Feed
    let receive: @MainActor ([Wire])->Void
    private let batchLock=NSLock()
    private var batch:[Wire]=[], last=Date.distantPast
    init(_ feed:Feed,_ receive:@escaping @MainActor ([Wire])->Void){self.feed=feed;self.receive=receive}
    // Python holds its interpreter lock while delivering events, including events
    // from the directory walker. finish runs after both scan threads have joined.
    func append(_ event:Wire){
        batchLock.lock();defer{batchLock.unlock()}
        batch.append(event)
        if batch.count>=40 || Date().timeIntervalSince(last)>0.08 || event.kind=="end" {
            let events=batch;batch.removeAll(keepingCapacity:true);last=Date()
            DispatchQueue.main.async {self.receive(events)}
        }
    }
}
#endif
final class Feed: @unchecked Sendable {
    private let lock=NSLock()
    private var stopped=false
    var cancelled:Bool {lock.lock();defer{lock.unlock()};return stopped}
    func cancel(){lock.lock();stopped=true;lock.unlock()}
    #if !NATIVE_TRANSCRIPT
    func run(_ args:[String],receive:@escaping @MainActor ([Wire])->Void){
        let queue=args.first=="scan" ? DispatchQueue.global(qos:.utility):Engine.reads
        queue.async { [self] in
            guard !cancelled else{return}
            let sink=EventSink(self,receive)
            #if RUST_MESSAGE_BATCH
            sink.batchMessages=args.first=="read"
            #endif
            defer{sink.append(Wire(kind:"end"))}
            do{
                if let problem=Engine.failure {sink.append(Wire(kind:"error",title:problem));return}
                var command=args
                #if RUST_MESSAGE_BATCH
                if sink.batchMessages{command[0]="rust-read"}
                #endif
                let data=try JSONEncoder().encode(command)
                let err=reader_run(String(decoding:data,as:UTF8.self),Unmanaged.passRetained(sink).toOpaque(),{ ctx,bytes,n in
                    let sink=Unmanaged<EventSink>.fromOpaque(ctx!).takeUnretainedValue()
                    guard !sink.feed.cancelled, let bytes else{return 0}
                    #if RUST_MESSAGE_BATCH
                    if sink.batchMessages{
                        guard let events=RustMessageDecoder.decode(bytes,count:n) else{return 0}
                        DispatchQueue.main.async {sink.receive(events)}
                        return 1
                    }
                    #endif
                    guard let event=try? sink.decoder.decode(Wire.self,from:Data(bytes:bytes,count:n)) else{return 0}
                    sink.append(event);return 1
                },{ctx in Unmanaged<EventSink>.fromOpaque(ctx!).release()})
                if let err {defer{free(err)};if !cancelled {sink.append(Wire(kind:"error",title:String(cString:err)))}}
            }catch{sink.append(Wire(kind:"error",title:error.localizedDescription))}
        }
    }
    #endif
}

@MainActor final class Library: ObservableObject {
    private var projectsRevision=0
    private let projectsCache=RowSections<Project>()
    @Published private(set) var projects: [Project] = [] {didSet{projectsRevision+=1}}
    func hasSessions(_ p:String)->Bool{
        #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
        return indexes[p] != nil
        #else
        return byProject[p]?.isEmpty == false
        #endif
    }
    func projectsSections(_ pins:Set<String>,_ periods:RowPeriods,hideEmpty:Bool=false)->[RowSection<Project>]{
        let sections=projectsCache.grouped(projects,revision:projectsRevision,pins:pins,periods:periods){$0.latest}
        guard hideEmpty else{return sections}
        return sections.compactMap{section in
            let items=section.items.filter{hasSessions($0.id)}
            return items.isEmpty ? nil:RowSection(id:section.id,items:items)
        }
    }
    private(set) var duplicateNames:Set<String>=[]
    @Published private var aliases=UserDefaults.standard.dictionary(forKey:"project.aliases") as? [String:String] ?? [:]
    func name(for p:Project)->String{aliases[p.id] ?? (p.name.isEmpty ? p.id:p.name)}
    func name(for path:String)->String{byPath[path].map(name(for:)) ?? URL(fileURLWithPath:path).lastPathComponent}
    var currentProject:Project?{byPath[path]}
    #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
    private var indexes:[String:SessionIndex]=[:]
    var currentSession:Session?{indexes[path]?.row(sid)}
    var sessionSources:String{indexes[path]?.sources ?? ""}
    #else
    #if SWITCH_CACHE
    private var sortedCache:[String:[Session]]=[:]
    #endif
    var currentSession:Session?{byProject[path]?[sid]}
    private var authorCounts:[String:[String:Int]]=[:]
    var sessionSources:String{
        let counts=authorCounts[path] ?? [:]
        return counts.keys.sorted().map{"\($0) · \(counts[$0]!)"}.joined(separator:"　/　")
    }
    #endif
    func setAlias(_ text:String,for p:Project){
        let name=text.trimmingCharacters(in:.whitespacesAndNewlines)
        aliases[p.id]=(name.isEmpty || name==p.name) ? nil:name
        UserDefaults.standard.set(aliases,forKey:"project.aliases")
        updateDuplicateNames()
    }
    private func updateDuplicateNames(){
        duplicateNames=Set(Dictionary(grouping:byPath.values,by:name(for:)).filter{$0.value.count>1}.keys)
    }
    private var sessionsRevision=0
    private let sessionsCache=RowSections<Session>()
    @Published private(set) var sessions: [Session] = [] {didSet{sessionsRevision+=1}}
    func sessionsSections(_ pins:Set<String>,_ periods:RowPeriods)->[RowSection<Session>]{
        sessionsCache.grouped(sessions,revision:sessionsRevision,pins:pins,periods:periods){$0.time}
    }
    private(set) var transcriptRevision=0
    @Published var messages: [Message] = [] {didSet{transcriptRevision+=1}}
    @Published var path = ""
    @Published var sid = ""
    @Published var status = "正在发现项目…"
    @Published var reading = ""
    @Published var indexing = true
    private var byPath: [String: Project] = [:]
    #if !NATIVE_TRANSCRIPT || SWITCH_REFERENCE
    private var byProject:[String:[String:Session]] = [:]
    #endif
    private var scan = Feed(), reader: Feed?, generation = 0
    private var replacement:Library?
    private var started = false
    @Published private(set) var admissionsRevision=0
    @Published private(set) var searchRevision=0
    func searchRow(_ k:TitleKey)->Session? {
        #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
        return indexes[k.path]?.row(k.id)
        #else
        return byProject[k.path]?[k.id]
        #endif
    }
    #if NATIVE_TRANSCRIPT
    private var watch:SessionWatch?, pendingPaths=Set<String>(), reconcile=false, liveBusy=false
    private var scheduled:Task<Void,Never>?
    private var snapshotPoll:Task<Void,Never>?
    private var cooldown:[String:Date]=[:]
    private func noteChange(_ file:String?){
        if let file {pendingPaths.insert(file)} else {reconcile=true}
        scheduleLive()
    }
    private func scheduleLive(){
        guard !indexing,!liveBusy,!scan.cancelled,scheduled==nil,reconcile || !pendingPaths.isEmpty else{return}
        scheduled=Task { @MainActor [weak self] in
            try? await Task.sleep(for:.seconds(1))
            guard let self,!Task.isCancelled else{return}
            self.scheduled=nil;self.drainChanges()
        }
    }
    private func drainChanges(){
        guard !indexing,!liveBusy,!scan.cancelled else{return}
        if reconcile {
            reconcile=false;pendingPaths.removeAll();indexing=true
            scan.runScan([]){[weak self] batch in self?.consumeScan(batch)}
            return
        }
        let now=Date()
        cooldown=cooldown.filter{$0.value>now}
        let files=pendingPaths.filter{cooldown[$0]==nil}
        guard !files.isEmpty else{scheduleLive();return}
        pendingPaths.subtract(files);liveBusy=true
        var staged:[LibraryEvent]=[]
        scan.runChangedOrScan(Array(files),incremental:true,fallback:{[weak self] in
            self?.liveBusy=false;self?.noteChange(nil)
        }){[weak self] batch in
            guard let self,!self.scan.cancelled else{return}
            for event in batch {
                switch event {
                case .retryPath(let file):
                    // The last write may already have delivered its only notification.
                    self.pendingPaths.insert(file)
                    self.cooldown[file]=Date().addingTimeInterval(8)
                case .done:
                    #if !SWITCH_REFERENCE
                    let newlyListed=staged.contains{if case .session(let p,let s)=$0{return self.indexes[p]?.row(s.id)==nil};return false}
                    #else
                    let newlyListed=true
                    #endif
                    self.applyScan(staged)
                    if !staged.isEmpty {self.searchRevision+=1}
                    if newlyListed{self.admissionsRevision+=1}
                    // Bound full transcript recompilation during continuous writes.
                    // Empty headers stay immediately eligible for their first message.
                    if staged.contains(where:{if case .session=$0{return true};return false}){
                        for f in files{self.cooldown[f]=Date().addingTimeInterval(8)}
                    }
                    self.liveBusy=false;self.scheduleLive()
                case .error(let reason):
                    self.status="会话更新失败："+reason;self.liveBusy=false;self.scheduleLive()
                default:staged.append(event)
                }
            }
        }
    }
    func refreshSessions(){noteChange(nil)}
    #endif
    #if SCAN_ORACLE
    func start(watchEvents:Bool=true){startLibrary(watchEvents:watchEvents)}
    #else
    func start(){startLibrary(watchEvents:true)}
    #endif
    private func startLibrary(watchEvents:Bool) {
        guard !started else { return }; started = true
        // Mounted local volumes only: do not wake network shares to scan them.
        let volumes = FileManager.default.mountedVolumeURLs(includingResourceValuesForKeys:[.volumeIsLocalKey],options:[.skipHiddenVolumes]) ?? []
        let mounted = volumes.filter { $0.path.hasPrefix("/Volumes/") && (try? $0.resourceValues(forKeys:[.volumeIsLocalKey]).volumeIsLocal) == true }
        let roots=["/"] + mounted.map(\.path)
        #if NATIVE_TRANSCRIPT
        let home=ProcessInfo.processInfo.environment["HOME"] ?? FileManager.default.homeDirectoryForCurrentUser.path
        if watchEvents {
            watch=SessionWatch(home:home){[weak self] file in self?.noteChange(file)}
            if watch?.start() != true {watch=nil}
        }
        snapshotPoll=Task { @MainActor [weak self] in
            var epoch:Int64=0
            while !Task.isCancelled {
                do {try await Task.sleep(for:.seconds(2))} catch {return}
                guard let self,!self.scan.cancelled else{return}
                if self.indexing || self.liveBusy {continue}
                let baseline=epoch
                let (changed,observed)=await Task.detached(priority:.utility){
                    var current=baseline
                    let changed=ns_snapshot_changed(home,&current)
                    return (changed,current)
                }.value
                epoch=observed
                if changed && !Task.isCancelled {self.noteChange(nil)}
            }
        }
        #if SCAN_ORACLE
        let scanRoots=[home+"/projects"]
        #else
        let scanRoots=roots
        #endif
        scan.runScan(scanRoots){[weak self] in self?.consumeScan($0)}
        #else
        scan.run(["scan"] + roots) { [weak self] in self?.accept($0) }
        #endif
    }
    func consumeScan(_ batch:[LibraryEvent]){
        #if NATIVE_TRANSCRIPT
        defer {
            if started && !indexing && watch==nil {status+=" · 自动监听未启用，可按 ⌘R 刷新"}
            scheduleLive()
        }
        #endif
        if let mark=batch.firstIndex(where:{if case .restored=$0{return true};return false}){
            applyScan(batch[..<mark]);status="已加载缓存 · 正在核对更新…";replacement=Library()
            if mark+1<batch.count{consumeScan(Array(batch[(mark+1)...]))};return
        }
        guard let staged=replacement else{applyScan(batch);return}
        if let problem=batch.compactMap({if case .error(let s)=$0{return s};return nil}).first{
            replacement=nil;indexing=false;status="核对失败 · 保留上次快照："+problem
            // Permission may have changed despite the failed reconciliation.
            if !sid.isEmpty{chooseSession(sid,refresh:true)}
            return
        }
        staged.applyScan(batch)
        guard !staged.indexing else{return}
        let oldPath=path,oldID=sid
        byPath=staged.byPath;projects=staged.projects;updateDuplicateNames()
        #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
        indexes=staged.indexes
        #else
        byProject=staged.byProject;authorCounts=staged.authorCounts
        #endif
        replacement=nil;indexing=false;status=staged.status
        if byPath[oldPath] != nil{
            #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
            sessions=indexes[oldPath]?.enter() ?? []
            #else
            refresh()
            #endif
            if !oldID.isEmpty{
                if currentSession != nil{chooseSession(oldID,refresh:true)}
                else{reader?.cancel();generation+=1;sid="";messages=[];reading=""}
            }
        }else{choose(staged.path)}
    }
    func stop() {
        #if NATIVE_TRANSCRIPT
        watch?.stop();watch=nil;scheduled?.cancel();scheduled=nil
        snapshotPoll?.cancel();snapshotPoll=nil
        #endif
        scan.cancel();reader?.cancel()
    }
    func accept(_ batch:[Wire]) {applyScan(batch.lazy.compactMap(LibraryEvent.init))}
    func applyScan<S:Sequence>(_ batch:S) where S.Element==LibraryEvent {
        var changed=false, namesChanged=false
        #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
        var visibleChanged=false
        #else
        var updates:[String:Session]=[:]
        #endif
        for e in batch {
            switch e {
            case .project(let project):
                let p=project.id
                namesChanged = namesChanged || byPath[p]==nil; byPath[p]=project; changed=true
            case .session(let p,let row):
                #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
                let index:SessionIndex
                if let existing=indexes[p]{index=existing}else{index=SessionIndex();indexes[p]=index}
                index.put(row);if p==path{visibleChanged=true}
                #else
                #if SWITCH_CACHE
                sortedCache[p]=nil
                #endif
                let id=row.id
                let prior=byProject[p,default:[:]].updateValue(row,forKey:id)
                if prior?.author != row.author{
                    if let old=prior?.author{
                        authorCounts[p]?[old,default:0]-=1
                        if authorCounts[p]?[old]==0{authorCounts[p]?[old]=nil}
                    }
                    authorCounts[p,default:[:]][row.author,default:0]+=1
                }
                if path==p {updates[id]=row}
                #endif
                if row.time > (byPath[p]?.latest ?? 0) { byPath[p]?.latest=row.time; changed=true }
            case .restored,.retryPath:break
            case .indexed: status="会话索引就绪 · 仍在发现项目…"
            case .done(let count): indexing=false; status=count>0 ? "扫描结束 · 部分位置或文件不可读" : "扫描完成"
            case .error(let detail): indexing=false; status="扫描失败："+detail
            }
        }
        if namesChanged {updateDuplicateNames()}
        if changed {projects=byPath.values.sorted { ($0.latest,$0.id) > ($1.latest,$1.id) }}
        #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
        if path.isEmpty, let first=projects.first(where:{indexes[$0.id] != nil}) ?? (!indexing ? projects.first:nil){
            choose(first.id)
        }else if visibleChanged{indexes[path]?.publish(into:&sessions)}
        #else
        if path.isEmpty, let first=projects.first(where:{byProject[$0.id] != nil}) ?? (!indexing ? projects.first:nil) {
            choose(first.id)
        } else if !updates.isEmpty {merge(updates)}
        #endif
    }
    #if !NATIVE_TRANSCRIPT || SWITCH_REFERENCE
    private func merge(_ updates:[String:Session]){
        // The visible list is already ordered. Sort only the changed batch and
        // merge it with untouched rows, including replacements for the same ID.
        let delta=updates.values.sorted { ($0.time,$0.id) > ($1.time,$1.id) }
        if byProject[path]?.count == sessions.count+delta.count,
           let tail=sessions.last, let head=delta.first, (tail.time,tail.id) > (head.time,head.id){
            sessions.append(contentsOf:delta);return
        }
        var merged:[Session]=[], i=0
        merged.reserveCapacity(sessions.count+delta.count)
        for row in sessions where updates[row.id]==nil{
            while i<delta.count && (delta[i].time,delta[i].id) > (row.time,row.id){
                merged.append(delta[i]);i+=1
            }
            merged.append(row)
        }
        merged.append(contentsOf:delta[i...]);sessions=merged
    }
    private func refresh() {
        #if SWITCH_CACHE
        if let rows=sortedCache[path]{sessions=rows;return}
        #endif
        sessions=(byProject[path] ?? [:]).values.sorted { ($0.time,$0.id) > ($1.time,$1.id) }
        #if SWITCH_CACHE
        sortedCache[path]=sessions
        #endif
    }
    #endif
    func choose(_ new:String) {
        guard new != path || !sid.isEmpty else{return}
        reader?.cancel();generation+=1
        #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
        indexes[path]?.leave(sessions)
        #elseif SWITCH_CACHE
        sortedCache[path]=sessions
        #endif
        path=new;sid="";messages=[];reading=""
        #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
        sessions=indexes[path]?.enter() ?? []
        #else
        refresh()
        #endif
    }
    func chooseSession(_ new:String,refresh:Bool=false) {
        #if NATIVE_TRANSCRIPT && !SWITCH_REFERENCE
        guard refresh || new != sid, let row=indexes[path]?.row(new) else{return}
        #else
        guard refresh || new != sid, let row=byProject[path]?[new] else{return}
        #endif
        reader?.cancel();generation+=1;let token=generation
        sid=new
        if !refresh{messages=[]}
        if !refresh || messages.isEmpty{reading="正在读取对话…"}
        let feed=Feed(); reader=feed
        let project=path
        #if !NATIVE_TRANSCRIPT
        func readCompatible(){
            var pending:[Message]=[], failure:String?
            feed.run(["read",project,new]) { [weak self] batch in
                guard let self,token==self.generation else{return}
                for e in batch {
                    if e.kind=="message" { pending.append(Message(id:pending.count,body:e.title ?? "",user:e.client=="user",time:e.time ?? 0)) }
                    if e.kind=="error" { failure=e.title ?? "读取失败" }
                    if e.kind=="end" { self.messages=pending; self.reading=failure.map{"原对话不可读："+$0} ?? (pending.isEmpty ? "没有可见发言":"") }
                }
            }
        }
        #endif
        #if NATIVE_TRANSCRIPT
        Engine.reads.async { [weak self] in
            let result=NativeRead.read(home:ProcessInfo.processInfo.environment["HOME"] ?? FileManager.default.homeDirectoryForCurrentUser.path,project:project,id:new,stopped:{feed.cancelled})
            DispatchQueue.main.async { [weak self] in
                guard let self,self.generation==token,!feed.cancelled else{return}
                switch result{
                case .complete(let rows,let retained):if !refresh || self.messages != rows{self.messages=rows};self.reading=rows.isEmpty ? "没有可见发言":(retained ? "显示已保存的脱壳快照":"")
                case .failed(let rows,let problem):self.messages=rows;self.reading="原对话不可读："+problem
                case .cancelled:break
                }
            }
        }
        #else
        readCompatible()
        #endif
    }
}
