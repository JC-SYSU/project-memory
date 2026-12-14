import Foundation

@main enum LibraryIndexTests{
    @MainActor static func main(){
        let lib=Library(), a="/library-test/a/demo", b="/library-test/b/demo"
        lib.accept([Wire(kind:"project",path:a),Wire(kind:"project",path:b)])
        precondition(lib.duplicateNames.contains("demo"))
        let started=ContinuousClock.now
        var oracle:[String:Session]=[:]
        func apply(_ events:[Wire]){
            lib.accept(events)
            for e in events where e.path==a{
                oracle[e.id!]=Session(id:e.id!,title:e.title ?? e.id!,client:e.client!,time:e.time!,available:false)
            }
        }
        func check(){
            let expected=oracle.values.sorted{($0.time,$0.id)>($1.time,$1.id)}
            precondition(lib.sessions.map(\.id)==expected.map(\.id))
            precondition(lib.sessions.map(\.title)==expected.map(\.title))
            let counts=Dictionary(grouping:expected,by:\.author)
            precondition(lib.sessionSources==counts.keys.sorted().map{"\($0) · \(counts[$0]!.count)"}.joined(separator:"　/　"))
        }
        for batch in 0..<250 {
            apply((0..<40).map{i in let n=batch*40+i
                return Wire(kind:"session",path:a,id:"s\(n)",client:"codex",time:Double(10000-n))
            })
        }
        check()
        lib.chooseSession("s30")
        apply([Wire(kind:"session",path:a,id:"s30",client:"claude-code",title:"new",time:0),
               Wire(kind:"session",path:a,id:"s31",client:"codex",time:0),
               Wire(kind:"session",path:a,id:"s31",client:"codex",time:10001),
               Wire(kind:"session",path:b,id:"s30",client:"codex",title:"other",time:0)])
        check();precondition(lib.currentSession?.title=="new")
        lib.choose(b);precondition(lib.currentSession==nil && lib.sessions.map(\.title)==["other"])
        lib.choose(a);check()
        lib.choose(b)
        apply([Wire(kind:"session",path:a,id:"é",client:"codex",time:-0.0),
               Wire(kind:"session",path:a,id:"e\u{301}",client:"claude-code",title:"same ID",time:0.0),
               Wire(kind:"session",path:a,id:"Å",client:"codex",time:0.0),
               Wire(kind:"session",path:a,id:"z",client:"codex",time:0.0)])
        lib.choose(a);check();lib.chooseSession("é")
        precondition(lib.currentSession?.title=="same ID")
        lib.choose(b);lib.choose(a);check()
        print("Index ordering, replacements, selection and source counts passed:",started.duration(to:.now))
    }
}
