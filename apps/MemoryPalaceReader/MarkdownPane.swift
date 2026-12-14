import SwiftUI
import WebKit

struct MarkdownEntry:Encodable {
    var body:String, label="", mine=false, source=false
}

struct TranscriptPages {
    let count:Int, entries:(Range<Int>)->[MarkdownEntry]
    func page(before end:Int)->(start:Int,rows:[MarkdownEntry])?{
        guard (0...count).contains(end) else{return nil}
        let start=max(0,end-24)
        return (start,entries(start..<end))
    }
}

// One scrolling web view per reading surface, never one web process per bubble.
struct MarkdownPane:NSViewRepresentable {
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    @Environment(\.readerDestination) private var destination
    let key:String, mode:String
    var onHeight:((CGFloat)->Void)?=nil
    let entries:()->[MarkdownEntry]
    private let anchor:Int?
    private let transcript:TranscriptPages?
    init(key:String,mode:String,onHeight:((CGFloat)->Void)?=nil,entries:@escaping ()->[MarkdownEntry]){
        self.key=key;self.mode=mode;self.onHeight=onHeight;self.entries=entries;transcript=nil;anchor=nil
    }
    init(key:String,anchor:Int?=nil,transcript:TranscriptPages){
        self.anchor=anchor
        self.key=key;mode="chat";self.transcript=transcript;entries={[]}
    }
    private static func asset(_ name:String,_ ext:String)->String{
        guard let url=Bundle.main.url(forResource:name,withExtension:ext,subdirectory:"Rendering"),
              let s=try? String(contentsOf:url,encoding:.utf8) else{preconditionFailure("Missing reader resource: "+name)}
        return s
    }
    private static let script=asset("markdown-it","js")+"\n;"+asset("reader","js")
    private static let css=ReaderTheme.css+asset("reader","css")
    final class Coordinator:NSObject,WKNavigationDelegate,WKScriptMessageHandler,WKScriptMessageHandlerWithReply{
        var transcript:TranscriptPages?
        func userContentController(_ controller:WKUserContentController,didReceive message:WKScriptMessage,
                                   replyHandler:@escaping (Any?,String?)->Void){
            guard message.frameInfo.isMainFrame,let request=message.body as? [String:Any],
                  request["revision"] as? Int==revision else{replyHandler(nil,"stale page");return}
            if message.name=="copyBubble"{
                guard let body=request["body"] as? String else{replyHandler(nil,"missing Markdown");return}
                replyHandler(copyValue(body),nil)
                return
            }
            guard let pages=transcript else{replyHandler(nil,"stale page");return}
            let end=request["before"] as? Int ?? min(((request["after"] as? Int) ?? -24)+24,pages.count)
            guard end>0,
                  var page=pages.page(before:end) else{replyHandler(nil,"stale page");return}
            if let start=request["after"] as? Int, (0..<end).contains(start){page=(start,pages.entries(start..<end))}
            let rows:[[String:Any]]=page.rows.map{["body":$0.body,"label":$0.label,"mine":$0.mine,"source":$0.source]}
            replyHandler(["start":page.start,"rows":rows],nil)
        }
        var reportHeight:((CGFloat)->Void)?
        func userContentController(_ controller:WKUserContentController,didReceive message:WKScriptMessage){
            guard message.frameInfo.isMainFrame else{return}
            if message.name=="transcriptPainted"{
                guard let frame=message.body as? Int,frame==revision else{return}
                message.webView?.alphaValue=1
                return
            }
            if message.name=="noteHeight",let height=message.body as? Double,height.isFinite,height>0{reportHeight?(ceil(height))}
        }
        var face=ReaderTypeface(family:"")
        var revision=0
        var loaded:String?,targetTheme=ReaderTheme.garden
        func applyTheme(_ webView:WKWebView){
            webView.callAsyncJavaScript("""
                const root = document.documentElement;
                root.removeAttribute('style'); root.dataset.theme = theme;
                if (family) root.style.setProperty('--reader-font', mono ? 'ui-monospace' : CSS.escape(family));
                """,arguments:["theme":targetTheme.rawValue,"family":face.family,"mono":face.family==ReaderTypeface.systemMono],
                in:nil,in:.page,completionHandler:nil)
        }
        func webView(_ webView:WKWebView,didFinish navigation:WKNavigation!){applyTheme(webView)}

        func webView(_ webView:WKWebView,decidePolicyFor action:WKNavigationAction,decisionHandler:@escaping(WKNavigationActionPolicy)->Void){
            if action.navigationType == .linkActivated {
                if let url=action.request.url,["https","http","mailto"].contains(url.scheme?.lowercased() ?? ""){
                    NSWorkspace.shared.open(url)
                }
                decisionHandler(.cancel)
            }else{decisionHandler(action.request.url?.absoluteString=="about:blank" ? .allow:.cancel)}
        }
    }
    func makeCoordinator()->Coordinator{Coordinator()}
    func makeNSView(context:Context)->WKWebView{
        let config=WKWebViewConfiguration()
        if mode=="chat"{
            config.userContentController.add(context.coordinator,name:"transcriptPainted")
            config.userContentController.addScriptMessageHandler(context.coordinator,contentWorld:.page,name:"earlierPage")
        }
        if mode=="chat" || mode=="excerpt"{
            config.userContentController.addScriptMessageHandler(context.coordinator,contentWorld:.page,name:"copyBubble")
        }
        if mode=="note"{config.userContentController.add(context.coordinator,name:"noteHeight")}
        config.websiteDataStore = .nonPersistent()
        config.userContentController.addUserScript(WKUserScript(source:Self.script,injectionTime:.atDocumentEnd,forMainFrameOnly:true))
        let v=WKWebView(frame:.zero,configuration:config);v.navigationDelegate=context.coordinator;return v
    }
    func updateNSView(_ view:WKWebView,context:Context){
        context.coordinator.reportHeight=onHeight
        let changed=context.coordinator.targetTheme != destination || context.coordinator.face != face
        context.coordinator.face=face
        context.coordinator.targetTheme=destination
        view.underPageBackgroundColor=NSColor(theme.paper)
        guard context.coordinator.loaded != key else{
            if changed{context.coordinator.applyTheme(view)}
            return
        }
        // underPageBackgroundColor colors the overscroll area, not WebKit's blank first frame.
        // Keep the native pane visible until this specific document has painted its transcript.
        if mode=="chat"{view.alphaValue=0}
        context.coordinator.revision+=1
        context.coordinator.loaded=key
        context.coordinator.transcript=transcript
        let initial=transcript.flatMap{p in p.page(before:anchor.map{min(p.count,$0+13)} ?? p.count)}
        let json=String(decoding:(try? JSONEncoder().encode(initial?.rows ?? entries())) ?? Data("[]".utf8),as:UTF8.self)
            .replacingOccurrences(of:"&",with:"&amp;").replacingOccurrences(of:"<",with:"&lt;")
        view.loadHTMLString("""
        <!doctype html><html lang="zh-CN" data-theme="\(destination.rawValue)" style="\(theme.css)"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><style>\(Self.css)</style></head>
        <body class="\(mode)" data-revision="\(context.coordinator.revision)" data-start="\(initial?.start ?? 0)" data-anchor="\(anchor ?? -1)" data-count="\(transcript?.count ?? 0)"><textarea hidden id="payload">\(json)</textarea><button hidden id="earlier">加载更早的消息</button><main></main><button hidden id="later">加载后续消息</button></body></html>
        """,baseURL:nil)
    }
}
