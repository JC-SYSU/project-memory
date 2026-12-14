import AppKit
import SwiftUI

enum ScrollProbe { static var hits=0, paints=0, phases=0 }
// Observe only this fixture window. Do not intercept input or collect text.
@MainActor final class ManualScrollProbe:NSObject {
    let panes:[NSScrollView], file:FileHandle
    var lastInput=0.0, lastTick=0.0, lastCPU:UInt64=0, pane=0, kind="gesture", buffered=""
    var eventCount=0
    init(_ panes:[NSScrollView],_ url:URL){
        self.panes=panes
        try! Data("input\tpane\tevents\tgap_ms\tcpu_ms\ty\thits\tpaints\tphases\n".utf8).write(to:url)
        file=try! FileHandle(forWritingTo:url);try! file.seekToEnd()
    }
    func report(_ e:NSEvent){
        guard e.hasPreciseScrollingDeltas,
              let i=panes.firstIndex(where:{ $0.window===e.window && $0.bounds.contains($0.convert(e.locationInWindow,from:nil)) }) else{return}
        pane=i;lastInput=CACurrentMediaTime();kind=e.momentumPhase.isEmpty ? "gesture":"momentum";eventCount+=1
    }
    @objc func tick(_ link:CADisplayLink){
        let t=CACurrentMediaTime(), cpu=clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID)
        defer{lastTick=t;lastCPU=cpu;ScrollProbe.hits=0;ScrollProbe.paints=0;ScrollProbe.phases=0;eventCount=0}
        if lastTick>0 && t-lastInput<0.075 {
            buffered+="\(kind)\t\(pane)\t\(eventCount)\t\((t-lastTick)*1000)\t\(Double(cpu-lastCPU)/1e6)\t\(panes[pane].contentView.bounds.minY)\t\(ScrollProbe.hits)\t\(ScrollProbe.paints)\t\(ScrollProbe.phases)\n"
        }else{flush()}
    }
    func flush(){if !buffered.isEmpty{file.write(Data(buffered.utf8));buffered=""}}
}
// Synthetic catalogue only. The test build excludes ReaderWindow's discovery hook.
@main @MainActor enum ScrollBench {
    static func main() {
        let app=NSApplication.shared
        app.setActivationPolicy(.regular)
        let lib=Library(), root=FileManager.default.temporaryDirectory.appendingPathComponent("reader-scroll-"+UUID().uuidString)
        defer { try? FileManager.default.removeItem(at:root) }
        let now=Date().timeIntervalSince1970
        var events:[LibraryEvent]=[]
        for i in 0..<400 {
            let url=root.appendingPathComponent("项目-\(i)")
            try! FileManager.default.createDirectory(at:url,withIntermediateDirectories:true)
            events.append(.project(Project(id:url.path,memories:i,latest:now-Double(i)*3600)))
        }
        let path=root.appendingPathComponent("项目-0").path
        for i in 0..<4000 {
            events.append(.session(path,Session(id:"row-\(i)",title:i%3==0 ? "测试长标题在两行之间换行时的滚动表现 · 会话 \(i)":"会话 \(i)",client:i%2==0 ? "codex":"claude-code",time:now-Double(i)*600,available:true)))
        }
        lib.consumeScan(events+[.done(0)]);lib.choose(path)
        let host=NSHostingView(rootView:ReaderWindow(lib:lib).modifier(ReaderTypography()))
        let window=NSWindow(contentRect:NSRect(x:40,y:40,width:1050,height:640),styleMask:[.titled,.closable],backing:.buffered,defer:false)
        window.contentView=host;window.title="Synthetic scroll benchmark";window.makeKeyAndOrderFront(nil)
        app.activate(ignoringOtherApps:true)
        func views(_ view:NSView)->[NSScrollView] { (view as? NSScrollView).map{[$0]} ?? view.subviews.flatMap(views) }
        let result=Bundle.main.bundleURL.deletingPathExtension().appendingPathExtension("tsv")
        let clock={ CACurrentMediaTime() }
        var phase=0, step=0, placed=false, last=0.0, cpu:UInt64=0, table="input\tpane\tround\tstep\tgap_ms\tcpu_ms\ty\tcursor_inside\thits\tpaints\tphases\n"
        func finish(_ output:String) {
            try! output.write(to:result,atomically:true,encoding:.utf8)
            try? FileManager.default.removeItem(at:root)
            exit(0)
        }
        // Send local AppKit scrollWheel events, not global synthetic input. Each
        // stroke ends with a decaying momentum tail and reverses on the next stroke.
        func wheel(_ scroll:NSScrollView,_ step:Int) {
            let n=step%120, sign:Int32=step<120 ? -1:1
            let delta:Int32=n<70 ? 55:(n==70 || n==119 ? 0:max(1,Int32(55*exp(-Double(n-71)/14))))
            let cg=CGEvent(scrollWheelEvent2Source:nil,units:.pixel,wheelCount:1,wheel1:sign*delta,wheel2:0,wheel3:0)!
            cg.setIntegerValueField(.scrollWheelEventIsContinuous,value:1)
            cg.setIntegerValueField(.scrollWheelEventScrollPhase,value:n==0 ? 1:n<70 ? 2:n==70 ? 4:0)
            cg.setIntegerValueField(.scrollWheelEventMomentumPhase,value:n<71 ? 0:n==71 ? 1:n==119 ? 3:2)
            let event=NSEvent(cgEvent:cg)!
            precondition(event.hasPreciseScrollingDeltas && (n<=70 ? !event.phase.isEmpty:!event.momentumPhase.isEmpty))
            scroll.scrollWheel(with:event)
        }
        Timer.scheduledTimer(withTimeInterval:0.6,repeats:false){_ in MainActor.assumeIsolated {
            let panes=views(host).sorted{$0.convert(.zero,to:host).minX<$1.convert(.zero,to:host).minX}
            guard panes.count>=3 else {finish("No NSScrollView: \(panes.count)");return}
            if let label=Bundle.main.object(forInfoDictionaryKey:"ScrollBenchManual") as? String {
                window.center();window.title="触控板滚动对照 · "+label
                let probe=ManualScrollProbe(Array(panes.prefix(2)),result)
                let link=window.displayLink(target:probe,selector:#selector(ManualScrollProbe.tick(_:)))
                link.add(to:.main,forMode:.common)
                _=NSEvent.addLocalMonitorForEvents(matching:.scrollWheel){e in probe.report(e);return e}
                _=NotificationCenter.default.addObserver(forName:NSWindow.willCloseNotification,object:window,queue:.main){_ in
                    MainActor.assumeIsolated{probe.flush();try? FileManager.default.removeItem(at:root);exit(0)}
                }
                return
            }
            Timer.scheduledTimer(withTimeInterval:1/120.0,repeats:true){timer in MainActor.assumeIsolated {
                let pane=phase%2, scroll=panes[pane], clip=scroll.contentView
                if !placed {
                    // Move only our fixture window, not the user's pointer. The
                    // negative control parks it over the non-scrolling detail pane.
                    let target=phase<6 || phase>=12 ? clip:panes[2].contentView
                    let anchor=target.convert(NSPoint(x:target.bounds.midX,y:target.bounds.midY),to:nil)
                    let mouse=NSEvent.mouseLocation, onScreen=window.convertPoint(toScreen:anchor)
                    window.setFrameOrigin(NSPoint(x:window.frame.minX+mouse.x-onScreen.x,y:window.frame.minY+mouse.y-onScreen.y))
                    placed=true;return
                }
                let under=clip.convert(window.mouseLocationOutsideOfEventStream,from:nil)
                let inside=clip.bounds.contains(under)
                let t=clock(), c=clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID)
                if step>0 {
                    let input=phase>=12 ? "position":((step-1)%120<=70 ? "gesture":"momentum")
                    table+="\(input)\t\(pane)\t\((phase%6)/2)\t\(step)\t\((t-last)*1000)\t\(Double(c-cpu)/1e6)\t\(clip.bounds.minY)\t\(inside)\t\(ScrollProbe.hits)\t\(ScrollProbe.paints)\t\(ScrollProbe.phases)\n"
                }
                ScrollProbe.hits=0;ScrollProbe.paints=0;ScrollProbe.phases=0
                if step==240 {phase+=1;step=0;placed=false;if phase==18 {
                    timer.invalidate();finish(table);return
                };return}
                last=t;cpu=c
                if phase<12 {wheel(scroll,step)} else {
                let y=CGFloat(step<120 ? step+1:239-step)*55
                clip.scroll(to:NSPoint(x:0,y:y));scroll.reflectScrolledClipView(clip)
                }
                host.layoutSubtreeIfNeeded();window.displayIfNeeded()
                step+=1
            }}
        }}
        app.run()
    }
}
