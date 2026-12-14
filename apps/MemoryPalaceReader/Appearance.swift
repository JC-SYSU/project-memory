import SwiftUI
import AppKit

enum Palace {
    // Keep content inside its hover border; padding outside the hit target does not count.
    static let minimumHoverInset:CGFloat=3
    static func adaptive(_ light:Int,_ dark:Int)->Color{
        Color(nsColor:NSColor(name:nil){ appearance in
            let n=appearance.bestMatch(from:[.darkAqua,.aqua]) == .darkAqua ? dark:light
            return NSColor(srgbRed:CGFloat(n>>16)/255,green:CGFloat(n>>8 & 255)/255,blue:CGFloat(n & 255)/255,alpha:1)
        })
    }

}

// Native chrome and WebKit derive their colors from the same light/dark pairs.
struct ThemeColor {
    let light:Int,dark:Int
    let color:Color
    init(_ light:Int,_ dark:Int){self.light=light;self.dark=dark;color=Palace.adaptive(light,dark)}
    var css:String{String(format:"light-dark(#%06x,#%06x)",light,dark)}
}
struct ThemeColors {
    let paper,side,middle,ink,faint,rule,selected,accent:ThemeColor
    static let garden=Self(paper:.init(0xfffefa,0x22231f),side:.init(0xefefe9,0x292b26),middle:.init(0xf9f9f4,0x242621),ink:.init(0x292f2c,0xe7ebe4),faint:.init(0x666f66,0xb1b9ad),rule:.init(0xd9ddd4,0x40473e),selected:.init(0xdce7dc,0x344a3c),accent:.init(0x305a46,0xa9d5b8))
    // Sampled from Codex 260208.1016's blue-violet cloud, converted from Display P3 to sRGB.
    static let blue=Self(
        paper:.init(0xfcfcfc,0x1a1b1e),side:.init(0xeceef1,0x25272c),middle:.init(0xf5f6f8,0x202226),
        ink:.init(0x212237,0xf2f2fc),faint:.init(0x3d425c,0xbdbee0),rule:.init(0xd3d5e6,0x41435b),
        selected:.init(0xe2e5ff,0x2d2e50),accent:.init(0x4d4db8,0x998eff))
    // Match the local Codex chrome's warm paper and charcoal; its deeper clay keeps filled rows legible.
    static let orange=Self(
        paper:.init(0xfafaf7,0x171716),side:.init(0xeeede8,0x252523),middle:.init(0xf5f5f1,0x1e1e1c),
        ink:.init(0x262625,0xf2f2ee),faint:.init(0x5d5d59,0xb8b8b1),rule:.init(0xdbdbd5,0x40403b),
        selected:.init(0xf3e6df,0x3b2e28),accent:.init(0x9b4b31,0xdf947b))
}
enum ReaderTheme:String,CaseIterable{
    case garden,blue,orange
    init(client:String?){switch client{case "codex":self = .blue;case "claude-code":self = .orange;default:self = .garden}}
    var colors:ThemeColors{switch self{case .garden:return .garden;case .blue:return .blue;case .orange:return .orange}}

    static let css=allCases.map{t in
        ":root[data-theme="+t.rawValue+"]{"+ThemePaint(colors:t.colors).css+"}"
    }.joined()
}
// The presentation palette can be interrupted independently of session identity or layout.
@dynamicMemberLookup struct ThemePaint{
    let colors:ThemeColors
    subscript(dynamicMember key:KeyPath<ThemeColors,ThemeColor>)->Color{colors[keyPath:key].color}
    var css:String{
        let c=colors
        return "--paper:"+c.paper.css+";--side:"+c.side.css+";--ink:"+c.ink.css+";--faint:"+c.faint.css+";--rule:"+c.rule.css+";--sel:"+c.selected.css+";--accent:"+c.accent.css
    }
    func toward(_ target:ThemeColors,_ fraction:Double)->Self{
        func rgb(_ a:Int,_ b:Int)->Int{
            func channel(_ shift:Int)->Int{
                let x=(a>>shift)&255,y=(b>>shift)&255
                return Int((Double(x)+Double(y-x)*fraction).rounded())<<shift
            }
            return channel(16)|channel(8)|channel(0)
        }
        func mix(_ key:KeyPath<ThemeColors,ThemeColor>)->ThemeColor{
            let a=colors[keyPath:key],b=target[keyPath:key]
            return ThemeColor(rgb(a.light,b.light),rgb(a.dark,b.dark))
        }
        return Self(colors:ThemeColors(paper:mix(\.paper),side:mix(\.side),middle:mix(\.middle),ink:mix(\.ink),
                                      faint:mix(\.faint),rule:mix(\.rule),selected:mix(\.selected),accent:mix(\.accent)))
    }
}
struct ReaderTypeface:Equatable {
    static let systemMono="@system-monospaced"
    let family:String
    func sized(_ size:CGFloat,weight:Font.Weight = .regular)->Font {
        if family.isEmpty{return .system(size:size,weight:weight)}
        if family==Self.systemMono{return .system(size:size,weight:weight,design:.monospaced)}
        return .custom(family,fixedSize:size).weight(weight)
    }
    private func styled(_ original:Font,_ style:NSFont.TextStyle,weight:Font.Weight = .regular)->Font {
        family.isEmpty ? original:sized(NSFont.preferredFont(forTextStyle:style).pointSize,weight:weight)
    }
    var body:Font{styled(.body,.body)}
    var headline:Font{styled(.headline,.headline,weight:.semibold)}
    var caption:Font{styled(.caption,.caption1)}
    var caption2:Font{styled(.caption2,.caption2)}
    var callout:Font{styled(.callout,.callout)}
    var title:Font{styled(.title,.title1)}
}
struct ReaderTypography:ViewModifier {
    @AppStorage("appearance.fontFamily") private var family=""
    func body(content:Content)->some View {
        let face=ReaderTypeface(family:family)
        content.font(face.body).environment(\.readerTypeface,face)
    }
}
extension EnvironmentValues{
    @Entry var readerTypeface=ReaderTypeface(family:"")
    @Entry var readerTheme=ThemePaint(colors:.garden)
    @Entry var readerDestination:ReaderTheme = .garden
}

@discardableResult func copyValue(_ text:String,to board:NSPasteboard = .general)->Bool{
    board.clearContents();return board.setString(text,forType:.string)
}

@MainActor enum PalaceTouch{
    // Adaptive metadata layouts can report the same pointer entry more than once.
    private static var lastPoint:NSPoint?,lastTime:TimeInterval = -1
    static func entered(){
        guard NSEvent.pressedMouseButtons == 0 else{return}
        if let type=NSApp.currentEvent?.type,
           [.leftMouseDown,.leftMouseUp,.rightMouseDown,.rightMouseUp,.keyDown,.keyUp,.scrollWheel].contains(type){return}
        let point=NSEvent.mouseLocation,now=ProcessInfo.processInfo.systemUptime
        guard point != lastPoint || now-lastTime>0.06 else{return}
        lastPoint=point;lastTime=now
        NSHapticFeedbackManager.defaultPerformer.perform(.levelChange,performanceTime:.now)
    }
}

// Paint over, rather than replace, the selected fill or the primary button color.
private struct PointerPaint:ViewModifier{
    @Environment(\.readerTheme) private var theme
    @Environment(\.isEnabled) private var enabled
    @State private var inside=false
    let radius:CGFloat,pressed:Bool,primary:Bool,copyHaptic:Bool
    func body(content:Content)->some View{
        let color=primary ? theme.paper:theme.accent
        return content.overlay{
            if enabled && (inside || pressed){
                RoundedRectangle(cornerRadius:radius,style:.continuous)
                    .fill(color.opacity(pressed ? 0.23:0.11))
                    .strokeBorder(color.opacity(pressed ? 0.8:0.55),lineWidth:1)
                    .allowsHitTesting(false)
            }
        }.onHover{over in
            if copyHaptic && over && !inside && enabled{PalaceTouch.entered()}
            inside=over
        }
    }
}
extension View{
    func pointerPaint(_ radius:CGFloat,pressed:Bool=false,primary:Bool=false,copyHaptic:Bool=false)->some View{
        modifier(PointerPaint(radius:radius,pressed:pressed,primary:primary,copyHaptic:copyHaptic))
    }
}
struct PalacePlain:ButtonStyle{
    var radius:CGFloat=9,primary=false,copyHaptic=false
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration:Configuration)->some View{
        configuration.label.contentShape(Rectangle())
            .pointerPaint(radius,pressed:configuration.isPressed,primary:primary,copyHaptic:copyHaptic)
            .opacity(enabled ? 1:0.48)
    }
}

struct CopyChip:View{
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    let title:String,value:String,kind:String
    var mono=false
    let report:(String)->Void
    var body:some View{
        Button{report(copyValue(value) ? "已复制"+kind:"未能写入剪贴板")}label:{
            Text(verbatim:title).font(mono ? .system(size:12,design:.monospaced):face.sized(12))
                .lineLimit(1).truncationMode(.middle).foregroundStyle(theme.faint).padding(5)
        }.buttonStyle(PalacePlain(radius:7,copyHaptic:true)).allowsWindowActivationEvents()
            .help("复制"+kind+"："+value).accessibilityLabel("复制"+kind).accessibilityValue(value)
    }
}

enum PalaceActionTone {case quiet,outline,primary}
struct PalaceAction:ButtonStyle{
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    var tone:PalaceActionTone = .quiet
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration:Configuration)->some View{
        configuration.label.font(face.sized(14,weight:tone == .primary ? .semibold:.regular))
            .padding(.horizontal,10).padding(.vertical,6)
            .foregroundStyle(tone == .primary ? theme.paper:theme.ink)
            .background(tone == .primary ? theme.accent : configuration.isPressed ? theme.selected : tone == .outline ? theme.paper:.clear,in:RoundedRectangle(cornerRadius:10,style:.continuous))
            .overlay{if tone == .outline{RoundedRectangle(cornerRadius:10,style:.continuous).strokeBorder(theme.rule)}}
            .contentShape(Rectangle()).pointerPaint(10,pressed:configuration.isPressed,primary:tone == .primary).opacity(enabled ? (configuration.isPressed ? 0.83:1):0.48)
    }
}
struct PalaceTile:ButtonStyle{
    @Environment(\.readerTheme) private var theme
    let selected:Bool
    func makeBody(configuration:Configuration)->some View{
        configuration.label.frame(maxWidth:.infinity).padding(14)
            .foregroundStyle(selected ? theme.accent:theme.ink)
            .background(selected || configuration.isPressed ? theme.selected:theme.paper,in:RoundedRectangle(cornerRadius:12,style:.continuous))
            .overlay{RoundedRectangle(cornerRadius:12,style:.continuous).strokeBorder(selected ? theme.accent:theme.rule)}
            .contentShape(Rectangle()).pointerPaint(12,pressed:configuration.isPressed)
    }
}
struct RowCommand:Identifiable{
    let label:String
    var hoverIcon:String?=nil
    var disabled=false
    let run:()->Void
    var id:String{label}
}
// Scroll may move many rows past a stationary pointer. Keep the current
// hit without publishing intermediate highlights or creating their buttons.
final class ListHover {
    private var scrolling=false
    private var candidate:(id:UUID,paint:(Bool)->Void)?
    private var painted:(id:UUID,paint:(Bool)->Void)?
    func hit(_ id:UUID,_ inside:Bool,_ paint:@escaping(Bool)->Void) {
        if inside {candidate=(id,paint)}
        else if candidate?.id==id {candidate=nil}
        if !scrolling{update()}
    }
    func setScrolling(_ value:Bool) {
        guard scrolling != value else{return}
        scrolling=value;update()
    }
    private func update() {
        let next=scrolling ? nil:candidate
        guard painted?.id != next?.id else{return}
        painted?.paint(false);painted=next;next?.paint(true)
    }
}
// ScrollView owns scrolling; the row alone owns selection paint. A List
// paints focus-dependent selection behind custom content even with clear rows.
struct PalaceRows<Item:Identifiable,Content:View>:View where Item.ID==String{
    @Environment(\.readerTypeface) private var face
    let sections:[RowSection<Item>],selected:String?,choose:(String)->Void
    var rowSpacing:CGFloat=4
    var commands:(Item)->[RowCommand]={_ in []}
    var togglePin:((Item)->Void)?
    @ViewBuilder let content:(Item)->Content
    @State private var hoverGate=ListHover()
    @FocusState private var focused:String?
    @Environment(\.readerTheme) private var theme
    // A moved row needs a new scroll identity so LazyVStack refreshes its pin state.
    private struct RowPosition:Hashable{let section:RowBucket?,item:String}
    var body:some View{
        ScrollViewReader{proxy in ScrollView{
            LazyVStack(alignment:.leading,spacing:rowSpacing){ForEach(sections){section in
                if let key=section.id{
                    Text(key == .pinned ? "置顶　"+String(section.items.count):key.rawValue).font(face.caption.weight(.semibold)).foregroundStyle(theme.faint)
                        .padding(.leading,10).padding(.top,8).padding(.bottom,2).accessibilityAddTraits(.isHeader)
                }
                ForEach(section.items){item in
                    PalaceRow(hoverGate:hoverGate,selected:item.id==selected,select:{choose(item.id)},commands:commands(item),
                              pinned:section.id == .pinned,togglePin:togglePin.map{toggle in {toggle(item)}}){
                        content(item)
                    }.focused($focused,equals:item.id).id(RowPosition(section:section.id,item:item.id))
                }
            }}.padding(.horizontal,9).padding(.bottom,18)
        }.onScrollPhaseChange{_,phase in hoverGate.setScrolling(phase.isScrolling)}
        .onMoveCommand{direction in
            guard direction == .up || direction == .down else{return}
            let order=sections.flatMap{section in section.items.map{RowPosition(section:section.id,item:$0.id)}}
            guard let i=order.firstIndex(where:{$0.item==(focused ?? selected)}) else{return}
            let j=i+(direction == .up ? -1:1)
            guard order.indices.contains(j) else{return}
            let next=order[j];choose(next.item);proxy.scrollTo(next);focused=next.item
        }}
    }
}
private struct InboxReadStyle:ButtonStyle{
    func makeBody(configuration:Configuration)->some View{
        configuration.label.opacity(configuration.isPressed ? 0.84:1)
    }
}
private struct PalaceRow<Content:View>:View{
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    let hoverGate:ListHover
    @State private var hoverID=UUID()
    let selected:Bool,select:()->Void,commands:[RowCommand]
    let pinned:Bool,togglePin:(()->Void)?
    @ViewBuilder let content:()->Content
    @Environment(\.isFocused) private var rowFocused
    @Environment(\.accessibilityVoiceOverEnabled) private var voiceOver
    @Environment(\.accessibilitySwitchControlEnabled) private var switchControl
    @FocusState private var actionFocus:String?
    private var quick:RowCommand?{commands.first{$0.hoverIcon != nil}}
    private var showActions:Bool{hover || actionFocus != nil}
    @State private var hover=false
    private func actionButton(_ label:String,_ symbol:String,disabled:Bool=false,run:@escaping()->Void)->some View{
        Button(action:run){Image(systemName:symbol).font(.system(size:12,weight:.medium))
            .opacity(showActions ? 1:0).frame(width:24,height:24).contentShape(Rectangle())}
            .buttonStyle(PalacePlain(radius:6,primary:selected)).disabled(disabled)
            .accessibilityLabel(label).help(label).focused($actionFocus,equals:label)
            .allowsHitTesting(showActions)
    }
    var body:some View{
        ZStack(alignment:.trailing){
            Button(action:select){
                content().font(face.sized(14)).padding(.trailing,togglePin==nil ? 0:(quick==nil ? 20:46))
                    .frame(maxWidth:.infinity,alignment:.leading).padding(10).contentShape(Rectangle())
            }.buttonStyle(InboxReadStyle()).accessibilityAddTraits(selected ? .isSelected:[])
            // Keep the text inset constant. Only the active row needs two extra
            // buttons and their tracking/focus trees during pointer scrolling.
            if let togglePin,showActions || rowFocused || voiceOver || switchControl || NSApp.isFullKeyboardAccessEnabled {
                HStack(spacing:2){
                    if let quick,let symbol=quick.hoverIcon{
                        actionButton(quick.label,symbol,disabled:quick.disabled,run:quick.run)
                    }
                    actionButton(pinned ? "取消置顶":"置顶",pinned ? "pin.slash":"pin",run:togglePin)
                }.padding(.trailing,4)
            }
        }.foregroundStyle(selected ? theme.paper:theme.ink)
        .background(selected ? theme.accent:hover ? theme.ink.opacity(0.045):Color.clear,in:RoundedRectangle(cornerRadius:8,style:.continuous))
        .onHover{over in
            hoverGate.hit(hoverID,over){hover=$0}
        }.onDisappear{hoverGate.hit(hoverID,false){_ in}}
        .contextMenu{if let togglePin{Button(pinned ? "取消置顶":"置顶",action:togglePin)};ForEach(commands){c in Button(c.label,action:c.run).disabled(c.disabled)}}
    }
}
struct PaneWidths{
    var first=0.2,secondEdge=0.5
    func widths(_ w:CGFloat)->(CGFloat,CGFloat){
        let l=min(max(128,w*first),w-165-302)
        let edge=min(max(l+165,w*secondEdge),w-302)
        return(l,edge)
    }
}
struct PaneDivider:View{
    @Environment(\.readerTheme) private var theme
    let position:CGFloat,range:ClosedRange<CGFloat>,move:(CGFloat)->Void
    @State private var origin:CGFloat?
    @State private var inside=false
    var body:some View{Rectangle().fill(inside || origin != nil ? theme.accent:theme.rule).frame(width:inside || origin != nil ? 3:1)
        .padding(.vertical,inside || origin != nil ? Palace.minimumHoverInset:0).frame(width:10).contentShape(Rectangle())
        .onHover{over in
            inside=over
        }
        .gesture(DragGesture(minimumDistance:0,coordinateSpace:.global).onChanged{v in
            if origin==nil{origin=position}
            guard v.translation.width != 0 || position != origin else{return}
            move(min(range.upperBound,max(range.lowerBound,(origin ?? position)+v.translation.width)))
        }.onEnded{_ in origin=nil})}
}
