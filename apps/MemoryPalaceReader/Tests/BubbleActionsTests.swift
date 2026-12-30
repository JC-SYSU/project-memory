import WebKit

// Run from the reader directory. Use a private pasteboard and a temporary export folder.
@main @MainActor enum BubbleActionsTests {
    static func main() async throws {
        _ = NSApplication.shared
        let fm=FileManager.default, folder=fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try fm.createDirectory(at:folder,withIntermediateDirectories:false)
        defer { try? fm.removeItem(at:folder) }
        let source="# 标题\n\n~~~swift\nlet a = 1\n~~~\n\n"+String(repeating:"- 长消息 & [链接](https://example.org)  \n",count:120)
        let board=NSPasteboard.withUniqueName()
        defer { board.releaseGlobally() }
        for mine in [true,false] {
            let client=mine ? "Claude Code":"Codex"
            let origin=MessageOrigin(client:client,sessionID:"full-id",project:"/tmp/项目|A\nB")
            precondition(origin.clipboard(source,mine:mine,includeCitation:false)==source)
            let value=origin.clipboard(source,mine:mine,includeCitation:true)
            precondition(value.contains("| 角色 | \(mine ? "user":"assistant") |"))
            precondition(value.contains("| 客户端 | \(client) |") && value.contains("| 会话 ID | full-id |"))
            precondition(value.hasSuffix("| 项目路径 | /tmp/项目&#124;A&#10;B |\n\n"+source))
            precondition(copyValue(value,to:board) && board.string(forType:.string)==value)
        }
        let view=WKWebView(frame:CGRect(x:0,y:0,width:600,height:320))
        func asset(_ name:String)throws->String{try String(contentsOfFile:"Rendering/"+name,encoding:.utf8)}
        let script=try asset("markdown-it.js")+"\n;"+asset("reader.js")
        let css=try asset("reader.css")
        for mode in ["chat","excerpt","note"] {
            view.loadHTMLString("""
            <!doctype html><style>\(css)</style><body class="\(mode)" data-start="0" data-count="2" data-revision="7" data-anchor="-1">
            <textarea hidden id="payload"></textarea><button hidden id="earlier"></button><main></main><button hidden id="later"></button>
            """,baseURL:nil)
            while view.isLoading {try await Task.sleep(for:.milliseconds(20))}
            let results=try await view.callAsyncJavaScript("""
                const calls=[];
                const collect=async r=>{calls.push(r.body);return r.revision===7 && r.mine===(calls.length>3)};
                window.webkit={messageHandlers:{copyBubble:{postMessage:collect},exportBubble:{postMessage:collect}}};
                document.querySelector('#payload').value=JSON.stringify([{body:raw},{mine:true,body:raw}]);
                \(script)
                const buttons=document.querySelectorAll('.entry button');
                if(document.body.className==='note')return buttons.length?['unexpected']:[];
                const rect=s=>document.querySelector(s).getBoundingClientRect();
                const pin='.copy-rail button';
                window.scrollTo(0,650);
                if(Math.abs(rect(pin).top-6)>1 || rect('.bubble').top>=0)throw Error('sticky '+rect(pin).top);
                await buttons[0].onclick();
                window.scrollBy(0,rect('.bubble').bottom-45);
                if(!document.querySelector('.bubble .md > .bubble-actions') ||
                   rect('.bubble-actions').bottom>rect('.md').bottom ||
                   rect(pin).bottom>rect('.bubble-actions').top)throw Error('action bounds');
                await buttons[1].onclick();await buttons[2].onclick();
                window.scrollBy(0,150);
                if(rect(pin).bottom>0)throw Error('escaped bubble');
                await buttons[3].onclick();await buttons[4].onclick();
                if([...buttons].slice(0,5).some(b=>!b.title.startsWith('已')))throw Error('feedback');
                return calls;
                """,arguments:["raw":source],in:nil,contentWorld:.page) as! [String]
            if mode=="note"{precondition(results.isEmpty);continue}
            precondition(results==Array(repeating:source,count:5))
            precondition(copyValue(results[0],to:board) && board.string(forType:.string)==source)
            let file=try BubbleExport.save(results[2],in:folder)
            let data=try Data(contentsOf:file)
            precondition(file.pathExtension=="md" && data==Data(source.utf8))
            print(mode,"OK",file.lastPathComponent)
        }
        print("Bubble actions passed")
    }
}
