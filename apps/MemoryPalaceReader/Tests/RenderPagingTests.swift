import Foundation

@main enum RenderPagingTests{
    static func main(){
        for size in [0,1,23,24,25,48,53,24001]{
            var visits=0, end=size
            let pages=TranscriptPages(count:size){range in
                visits+=range.count
                return range.map{MarkdownEntry(body:String($0))}
            }
            repeat{
                let page=pages.page(before:end)!
                precondition(page.rows.map(\.body)==(max(0,end-24)..<end).map(String.init))
                end=page.start
            }while end>0
            precondition(visits==size && pages.page(before:-1)==nil && pages.page(before:size+1)==nil)
        }
        let cache=RowSections<Session>(), rows=(0..<10000).map{
            Session(id:String($0),title:"",client:"codex",time:Double($0),available:true)
        }
        var visits=0
        func run(_ revision:Int,_ pins:Set<String>,_ periods:RowPeriods)->[RowSection<Session>]{
            cache.grouped(rows,revision:revision,pins:pins,periods:periods){row in visits+=1;return row.time}
        }
        let now=Date(), periods=RowPeriods(now:now)
        for _ in 0..<24{precondition(run(1,[],periods).first?.items.count==10000)}
        precondition(visits==10000)
        precondition(run(1,["2"],periods).first?.items.map(\.id)==["2"])
        _=run(2,["2"],periods);_=run(2,["2"],RowPeriods(now:now.addingTimeInterval(172800)))
        precondition(visits==40000)
        print("Page boundaries and grouping cache hit/invalidation tests passed.")
    }
}
