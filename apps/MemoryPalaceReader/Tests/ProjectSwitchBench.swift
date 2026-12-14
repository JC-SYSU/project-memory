import Foundation

// Each process starts with two unvisited projects and an empty selected project.
// No helpers, user defaults changes, file scanning, or window rendering.
@main enum ProjectSwitchBench {
    @MainActor static func main(){
        let n=Int(CommandLine.arguments[1])!, lib=Library()
        let paths=["/switch-bench/A","/switch-bench/B"], now=Date(timeIntervalSince1970:1_795_600_000)
        let periods=RowPeriods(now:now),pins:Set<String>=["s000000000012"]
        lib.choose("/switch-bench/empty")
        func id(_ i:Int)->String{let s=String(i);return "s"+String(repeating:"0",count:12-s.count)+s}
        var reference=[[Session]]()
        for (p,path) in paths.enumerated(){
            lib.applyScan([.project(Project(id:path,memories:0,latest:0))])
            var expected=[Session]()
            for offset in stride(from:0,to:n,by:40){
                var batch=[LibraryEvent]()
                for i in offset..<min(offset+40,n){
                    let row=Session(id:id(i),title:"项目 \(p) · 会话 \(i)",client:i%4==0 ? "claude-code":"codex",
                        time:now.timeIntervalSince1970-Double((n-1-i)/3)*600,available:false)
                    expected.append(row);batch.append(.session(path,row))
                }
                lib.applyScan(batch)
            }
            reference.append(expected.sorted{($0.time,$0.id)>($1.time,$1.id)})
        }
        func check(_ p:Int){
            precondition(lib.sessions.count==n && lib.sid.isEmpty && lib.messages.isEmpty && lib.reading.isEmpty)
            precondition(zip(lib.sessions,reference[p]).allSatisfy{
                $0.id==$1.id && $0.time==$1.time && $0.client==$1.client && $0.title==$1.title && $0.available==$1.available
            })
        }
        func select(_ p:Int,_ phase:String){
            let start=DispatchTime.now().uptimeNanoseconds
            lib.choose(paths[p])
            let listed=DispatchTime.now().uptimeNanoseconds
            let groups=lib.sessionsSections(pins,periods)
            let grouped=DispatchTime.now().uptimeNanoseconds
            precondition(groups.flatMap{[$0.items.count]}.reduce(0,+)==n && groups.first?.id == .pinned && groups.first?.items.first?.id==pins.first)
            check(p)
            print(phase,listed-start,grouped-start,separator:"\t")
        }
        select(0,"first");select(1,"first")
        for i in 0..<12{select(i%2,"revisit")}
        for i in 0..<6{
            let p=i%2, k=n/2+i
            let new=Session(id:id(k),title:"替换 \(i)",client:"claude-code",time:now.timeIntervalSince1970+Double(i+1),available:false)
            lib.applyScan([.session(paths[p],new)])
            let old=reference[p].firstIndex{$0.id==new.id}!
            reference[p].remove(at:old);reference[p].insert(new,at:0)
            select(p,"updated")
        }
    }
}
