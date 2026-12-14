import Foundation

@main enum LaunchTests {
    @MainActor static func main()throws{
        let project="/tmp/一个项目 A's + B&#?%",id=UUID().uuidString.lowercased()
        let fresh=LaunchTarget(project:project,session:nil)
        let targets=[fresh]+Harness.allCases.map{
            LaunchTarget(project:project,session:Session(id:id,title:"来源",client:$0 == .codex ? "codex":"claude-code",time:0,available:true))
        }
        var cases=0
        for client in [nil]+Harness.allCases.map(Optional.some){
            for mode in [nil]+ContinueChoice.allCases.map(Optional.some){
                for terminal in [nil]+TerminalChoice.allCases.map(Optional.some){
                    for continuation in [nil]+Harness.allCases.map(Optional.some){
                        let choices=LaunchChoices(client:client,continueClient:continuation,mode:mode,terminal:terminal)
                        for target in targets{
                            cases+=1
                            let blank=target.session==nil,resume = !blank && mode == .resume
                            let expected=resume ? target.original:(blank ? client:continuation)
                            let answer=try choices.resolved(for:target)
                            if (!blank && mode==nil) || expected==nil || (expected == .claude && terminal==nil){
                                precondition(answer==nil);continue
                            }
                            if expected == .claude{
                                let args=blank ? []:(resume ? ["--resume",id]:["请使用 continue-session 技能读取并接续旧会话："+id])
                                precondition(answer == .claude(terminal!,args))
                            }else{
                                guard case let .codex(url)=answer,let link=URLComponents(url:url,resolvingAgainstBaseURL:false) else{fatalError("missing desktop link")}
                                precondition(link.scheme=="codex" && link.host=="threads" && link.path=="/"+(resume ? id:"new"))
                                let items=(link.queryItems ?? [])
                                precondition(items.count==(resume ? 0:(blank ? 1:2)))
                                if !resume{
                                    precondition(items.contains(URLQueryItem(name:"path",value:project)))
                                    precondition(link.percentEncodedQuery?.contains("+")==false)
                                    if !blank{precondition(items.contains(URLQueryItem(name:"prompt",value:"$continue-session "+id)))}
                                }
                            }
                        }
                    }
                }
            }
        }
        precondition(cases==243)
        for (source,available) in [(id,false),("bad-id",true)]{
            let bad=LaunchTarget(project:project,session:Session(id:source,title:"",client:"codex",time:0,available:available))
            for mode in ContinueChoice.allCases{
                if (try? bad.plan(.codex,mode,nil)) != nil {fatalError("invalid source accepted")}
            }
        }
        let f=Process(),pipe=Pipe()
        let q=project+"/'$(exit 23)'"
        f.executableURL=URL(fileURLWithPath:"/bin/sh");f.arguments=["-c","printf %s "+TerminalHandoff.quoted(q)]
        f.standardOutput=pipe;try f.run();f.waitUntilExit()
        precondition(String(decoding:pipe.fileHandleForReading.readDataToEndOfFile(),as:UTF8.self)==q)
        print("243 desktop and terminal preference routes, invalid source and shell argument checks passed.")
    }
}
