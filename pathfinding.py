import grid, node

class AStar:

    HORIZONTAL_COST = 10
    DIAGONAL_COST = 14

    @staticmethod
    def get_lowest_cost(set: list[node.Node]):
        lowest = set[0]

        for node in set:
            if node.f_cost() < lowest.f_cost():
                lowest = node

        return lowest

    @staticmethod
    def get_distance(a: node.Node, b: node.Node):
        x_dist = abs(a.x - b.x)
        y_dist = abs(a.y - b.y)

        diagonal_moves = min(x_dist, y_dist)
        horizontal_moves = max(x_dist, y_dist) - diagonal_moves

        return diagonal_moves * AStar.DIAGONAL_COST + horizontal_moves * AStar.HORIZONTAL_COST

    @staticmethod
    def retrace_path(start: node.Node, end: node.Node):
        path = []
        current = end

        while current != start:
            path.append(current)
            current = current.parent

        return path

    @staticmethod
    def find_path(grid: grid.Grid, start: node.Node, end: node.Node):

        open_set = []
        closed_set = []

        open_set.append(start)

        while len(open_set) > 0:

            current = AStar.get_lowest_cost(open_set)

            if current is end:
                return AStar.retrace_path(start, end)

            open_set.remove(current)
            closed_set.append(current)

            neighbours: list[node.Node] = grid.get_neighbours(current)

            for neighbour in neighbours:

                # Makes everything work, idk why some tiles are not traversable
                # if not neighbour.traversable:
                #     continue

                if neighbour in closed_set:
                    continue

                cost_to_neighbour = current.g_cost + AStar.get_distance(current, neighbour)
                neighbour_in_open = neighbour in open_set

                if cost_to_neighbour < current.g_cost or not neighbour_in_open:
                    neighbour.g_cost = cost_to_neighbour
                    neighbour.h_cost = AStar.get_distance(neighbour, end)
                    neighbour.parent = current

                    if not neighbour_in_open:
                        open_set.append(neighbour)

        # return []